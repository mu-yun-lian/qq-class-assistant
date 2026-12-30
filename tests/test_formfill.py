import tempfile
import unittest
from pathlib import Path

from app.formfill import fill_form, match_field

TEST_PROFILE = {
    "name": "测试学生", "student_id": "2025000001", "gender": "男", "college": "测试学院",
    "major": "计算机科学与技术", "class_name": "测试1班", "grade": "2025", "degree": "本科",
    "political_status": "", "gpa": None, "rank_percent": None, "english_level": "CET-4（480分）",
    "awards": ["测试一等奖"], "certificates": [], "volunteer_hours": 4, "skills": ["Python"],
    "interests": ["编程"], "contact": {"phone": "13800000000", "email": "student@example.com", "qq": "1000000001"},
}


class FormFillMatchTests(unittest.TestCase):
    def test_match_labels(self):
        self.assertEqual(match_field("姓名", TEST_PROFILE), ("name", "测试学生"))
        self.assertEqual(match_field("学号", TEST_PROFILE), ("student_id", "2025000001"))
        self.assertEqual(match_field("联系电话", TEST_PROFILE), ("phone", "13800000000"))
        self.assertEqual(match_field("电子邮箱", TEST_PROFILE), ("email", "student@example.com"))
        key, val = match_field("政治面貌", TEST_PROFILE)
        self.assertEqual(key, "political_status")
        self.assertIsNone(val)


class FormFillBrowserTests(unittest.TestCase):
    def test_fill_local_form(self):
        html = """<html><head><meta charset='utf-8'><title>测试报名表</title></head><body>
        <form>
        <label for='n'>姓名</label><input id='n' type='text'>
        <label for='sid'>学号</label><input id='sid' type='text'>
        <label for='col'>学院</label><input id='col' type='text'>
        <label for='maj'>专业</label><input id='maj' type='text'>
        <label for='ph'>联系电话</label><input id='ph' type='tel'>
        <label for='em'>邮箱</label><input id='em' type='email'>
        <label for='aw'>获奖情况</label><textarea id='aw'></textarea>
        <label><input type='radio' name='gender' value='男'>男</label>
        <label><input type='radio' name='gender' value='女'>女</label>
        <button type='button'>提交</button>
        </form></body></html>"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "form.html"
            p.write_text(html, encoding="utf-8")
            res = fill_form(p.as_uri(), TEST_PROFILE, profile_dir=Path(td) / "profile_browser", headless=True, submit=False)
            self.assertEqual(res["title"], "测试报名表")
            self.assertGreaterEqual(res["filled"], 6)
            keys = {f["key"]: f for f in res["fields"]}
            self.assertEqual(keys["name"]["status"], "filled")
            self.assertEqual(keys["student_id"]["status"], "filled")
            self.assertEqual(keys["phone"]["status"], "filled")
            self.assertTrue(res["screenshot"] and Path(res["screenshot"]).exists())
            self.assertFalse(res["submitted"])


if __name__ == "__main__":
    unittest.main()
