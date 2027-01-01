import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("GEMINI_API_KEY", "unit-test-key")

from scripts import daily_note


OLD_JUDGMENT = "沒有邏輯約束的高速推論只是加速呈現錯誤與隨機噪音。"
OPENING = "原文把測試條件列得很清楚，這是理解結果的起點。"
ENDING = "我的判斷是，這種限制條件比單一效能數字更值得保留。"


def make_note(title, content):
    return {
        "tag": "#opinion",
        "title": title,
        "paragraphs": [content],
        "topics": ["測試"],
        "chart": None,
    }


def long_content_773():
    middle_size = 773 - len(OPENING) - len(ENDING)
    base, extra = divmod(middle_size, 8)
    middle = ["中" * (base - 1 + (i < extra)) + "。" for i in range(8)]
    content = OPENING + "".join(middle) + ENDING
    assert len(content) == 773
    return content


class DailyNoteGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "state.json").write_text("{}", encoding="utf-8")
        (self.root / "docs" / "notes.json").write_text("[]", encoding="utf-8")

    def run_main_with_replies(self, replies):
        prompts = []

        def fake_gemini(prompt, **_kwargs):
            prompts.append(prompt)
            reply = replies[min(len(prompts) - 1, len(replies) - 1)]
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply, ensure_ascii=False)

        material = {
            "id": 123,
            "title": "測試素材",
            "url": "https://example.invalid/article",
            "hn": "https://example.invalid/discussion",
            "article": "測試原文",
            "top_comments": [],
        }
        output = io.StringIO()
        with patch.object(daily_note, "ROOT", self.root), \
             patch.object(daily_note, "DRY", False), \
             patch.object(daily_note, "VOICE_LINES", [OLD_JUDGMENT]), \
             patch.object(daily_note, "fetch_hn", return_value=material), \
             patch.object(daily_note, "pick_voice", return_value=[OLD_JUDGMENT]), \
             patch.object(daily_note, "gemini", side_effect=fake_gemini), \
             patch.dict(os.environ, {"SPEAK_TW": ""}), \
             contextlib.redirect_stdout(output):
            try:
                daily_note.main()
                exit_code = 0
            except SystemExit as exc:
                exit_code = exc.code
        return exit_code, output.getvalue(), prompts

    def test_sequential_failures_end_with_trimmed_published_note(self):
        copied = OLD_JUDGMENT + "我再回到原文確認條件，" + "這些背景補充讓測試脈絡更完整。" * 8
        title_too_long = "很長的標題" * 9
        too_long = long_content_773()
        replies = [
            make_note("測試標題", copied),
            make_note(title_too_long, "我先核對原文條件。" + "這段補充保持在規定長度之內。" * 12),
            make_note("保留原文條件", too_long),
        ]
        replies.extend(make_note("保留原文條件", too_long) for _ in range(daily_note.MAX_REWRITES))

        exit_code, output, prompts = self.run_main_with_replies(replies)

        self.assertEqual(exit_code, 0)
        self.assertIn("已截短", output)
        state_notes = json.loads((self.root / "docs" / "notes.json").read_text(encoding="utf-8"))
        self.assertEqual(len(state_notes), 1)
        content = state_notes[0]["content"]
        self.assertTrue(content.startswith(OPENING))
        self.assertTrue(content.endswith(ENDING))
        self.assertLessEqual(len(content), daily_note.CONTENT_MAX_CHARS)
        self.assertGreaterEqual(len(content), daily_note.CONTENT_MIN_CHARS)
        self.assertIn("標題長度：目前 45 字；上限 40 字，請刪除約 5 字。", prompts[2])
        self.assertIn("內文長度：目前 773 字；範圍 150 至 620 字，請刪除約 153 字。", prompts[3])

    def test_rewrite_that_still_copies_old_judgment_is_not_published(self):
        copied = OLD_JUDGMENT + "我再回到原文確認條件，" + "這些背景補充讓測試脈絡更完整。" * 8
        reply = make_note("測試標題", copied)

        exit_code, output, _prompts = self.run_main_with_replies([reply])

        self.assertEqual(exit_code, 1)
        self.assertIn("內文照抄了舊判斷", output)
        self.assertNotIn("已截短", output)
        self.assertEqual(json.loads((self.root / "docs" / "notes.json").read_text(encoding="utf-8")), [])

    def test_shared_product_names_are_not_copied_judgment(self):
        # 2026-12-30 停發:「Mistral 」含空格剛好 8 個字元,提到這家公司就被當成照抄
        lines = ["Mistral 5 混合架構需先算記憶體膨脹與吞吐再決定",
                 "跑完整核心時 Firecracker 搭 userfaultfd 較務實，需算清限制",
                 "Verified ZDR 稽核與 canary 僅降噪，例外留存仍需信任成本"]
        with patch.object(daily_note, "VOICE_LINES", lines):
            for text in ("2.6 GB 的 Marlin-4B 贏過 Mistral 24B 與 Gemma 12B。",
                         "Mistral 5 Nano 在這張卡上跑出 107.9 tok/s。",
                         "他們改用 Firecracker 隔離，Verified ZDR 則另外計價。"):
                self.assertIsNone(daily_note.copied_voice(text), text)
            for text, line in (("我的判斷：混合架構需先算記憶體膨脹與吞吐，再談採用。", lines[0]),
                               ("所以 Verified ZDR 稽核與 canary 僅降噪而已。", lines[2])):
                self.assertEqual(daily_note.copied_voice(text), line)

    def test_rewrite_prompt_includes_all_current_gate_failures(self):
        initial = make_note("標題" * 21, OLD_JUDGMENT)
        initial["tag"] = "#unknown"
        corrected = make_note("修正後標題", "我先核對原文條件。" + "這段補充交代測試背景與具體做法。" * 10)

        exit_code, _output, prompts = self.run_main_with_replies([initial, corrected])

        self.assertEqual(exit_code, 0)
        self.assertIn("內文照抄了舊判斷", prompts[1])
        self.assertIn("標籤「#unknown」不在允許清單內", prompts[1])
        self.assertIn("內文長度：目前", prompts[1])
        self.assertIn("標題長度：目前 42 字；上限 40 字", prompts[1])

    def test_gate_reports_every_independent_failure_with_length_details(self):
        note = {
            "tag": "#unknown",
            "title": "標題" * 21,
            "content": OLD_JUDGMENT,
        }
        with patch.object(daily_note, "VOICE_LINES", [OLD_JUDGMENT]), \
             patch.dict(os.environ, {"SPEAK_TW": ""}):
            errors = daily_note.gate(note)

        self.assertTrue(any("內文照抄了舊判斷" in error for error in errors))
        self.assertTrue(any("標籤「#unknown」" in error for error in errors))
        self.assertTrue(any("內文長度：目前" in error and "請補寫約" in error for error in errors))
        self.assertTrue(any("標題長度：目前 42 字；上限 40 字，請刪除約 2 字。" == error for error in errors))


    def published(self):
        return json.loads((self.root / "docs" / "notes.json").read_text(encoding="utf-8"))

    def test_length_only_draft_is_kept_when_later_rewrites_fail_other_checks(self):
        replies = [make_note("保留原文條件", long_content_773()),
                   make_note("保留原文條件", OLD_JUDGMENT + "這些背景補充讓測試脈絡更完整。" * 12)]

        exit_code, output, _prompts = self.run_main_with_replies(replies)

        self.assertEqual(exit_code, 0)
        self.assertIn("已截短", output)
        self.assertTrue(self.published()[0]["content"].startswith(OPENING))

    def test_length_only_draft_is_published_when_rewrite_times_out(self):
        exit_code, output, _prompts = self.run_main_with_replies(
            [make_note("保留原文條件", long_content_773()), TimeoutError("read timed out")])

        self.assertEqual(exit_code, 0)
        self.assertIn("已截短", output)
        self.assertEqual(len(self.published()), 1)


class GeminiRetryTests(unittest.TestCase):
    OK = json.dumps({"candidates": [{"content": {"parts": [{"text": "好"}]}}]}).encode()

    def call(self, outcomes):
        replies = [o if isinstance(o, Exception) else io.BytesIO(o) for o in outcomes]
        with patch.object(daily_note.urllib.request, "urlopen", side_effect=replies) as opened, \
             patch("time.sleep"), contextlib.redirect_stdout(io.StringIO()):
            return daily_note.gemini("x"), opened.call_count

    def test_retries_timeout_and_reply_without_candidates(self):
        self.assertEqual(self.call([TimeoutError("t"), b"{}", self.OK]), ("好", 3))

    def test_gives_up_after_three_attempts(self):
        with self.assertRaises(TimeoutError):
            self.call([TimeoutError("t")] * 3)


class CompanyNameTests(unittest.TestCase):
    def test_simplified_company_names_are_replaced(self):
        self.assertEqual(daily_note.fix_punct("英伟达、昇腾、腾讯、华为"), "英偉達、昇騰、騰訊、華為")  # speak-tw-ok


class TruncatedArticleTests(unittest.TestCase):
    # 2026-12-31:原文 27,995 字元只餵前 14000,筆記寫成原文「截斷在 RoPE 之後」
    COMPLAINT = "我的觀察：文章確實拆得夠白，但灰字太吃力，而且截斷在 RoPE 之後，連工具呼叫都沒碰到。"
    ENDING = "我的判斷：這篇適合當作入門前哨，不過它只停在 12 個 token 的推演與未完的示意。"

    def fetch(self, length):
        page = ("<html><body><p>" + "a" * length + "</p></body></html>").encode()
        story = {"id": 1, "type": "story", "title": "t", "url": "https://example.invalid/a"}
        with patch.object(daily_note, "_get", side_effect=lambda u, timeout=20: page if u == story["url"] else b"[1]"), \
             patch.object(daily_note, "_hn_item", return_value=story), \
             contextlib.redirect_stdout(io.StringIO()):
            return daily_note.fetch_hn(set(), only_id=1)

    def test_long_article_is_cut_and_marked(self):
        material = self.fetch(daily_note.ARTICLE_MAX_CHARS + 5000)
        self.assertEqual(len(material["article"]), daily_note.ARTICLE_MAX_CHARS)
        self.assertTrue(material["truncated"])
        prompt = daily_note._prompt(material, "")
        self.assertIn("只是原文的前段", prompt)
        self.assertIn("不要評論原文寫到哪裡為止", prompt)

    def test_short_article_is_not_marked(self):
        material = self.fetch(2000)
        self.assertFalse(material["truncated"])
        self.assertNotIn("只是原文的前段", daily_note._prompt(material, ""))

    def test_gate_rejects_complaints_about_the_cut_only_when_truncated(self):
        for text in (self.COMPLAINT, self.ENDING):
            note = {"tag": "#opinion", "title": "標題", "content": text + "這段補充交代背景。" * 15}
            with patch.object(daily_note, "VOICE_LINES", []), patch.dict(os.environ, {"SPEAK_TW": ""}):
                self.assertTrue(any("只給了前段" in e for e in daily_note.gate(note, truncated=True)), text)
                self.assertEqual(daily_note.gate(note), [])

    def test_gate_allows_truncation_as_a_topic(self):
        note = {"tag": "#opinion", "title": "標題",
                "content": "他們實測 context 截斷會讓 agent 忘記指令。" + "這段補充交代背景。" * 15}
        with patch.object(daily_note, "VOICE_LINES", []), patch.dict(os.environ, {"SPEAK_TW": ""}):
            self.assertEqual(daily_note.gate(note, truncated=True), [])


if __name__ == "__main__":
    unittest.main()
