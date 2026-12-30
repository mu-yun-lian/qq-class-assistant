import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from app.profile import Profile, evaluate_eligibility

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 30, 10, 0, 0, tzinfo=TZ)


def make_profile(**overrides):
    base = {
        "name": "张三", "student_id": "20250001", "gender": "男", "college": "计算机学院",
        "major": "计算机科学与技术", "grade": "2025", "degree": "本科", "political_status": "共青团员",
        "gpa": 3.6, "rank_percent": 8, "english_level": "CET-4", "awards": ["校级一等奖学金"],
        "volunteer_hours": 30, "interests": ["编程"], "auto_submit": {"online_task": True, "qualification": True, "competition": False},
    }
    base.update(overrides)
    return Profile(base)


class EligibilityTests(unittest.TestCase):
    def test_eligible_rank_and_grade(self):
        r = evaluate_eligibility("面向2025级本科生，成绩排名前10%，请踊跃申报。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "eligible", r)

    def test_ineligible_rank(self):
        r = evaluate_eligibility("要求成绩排名前5%。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "ineligible")

    def test_ineligible_gender(self):
        r = evaluate_eligibility("本次活动仅限女生报名。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "ineligible")

    def test_political(self):
        r = evaluate_eligibility("面向中共党员。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "ineligible")
        r2 = evaluate_eligibility("面向共青团员，志愿时长不少于20小时。", make_profile(), NOW)
        self.assertEqual(r2["verdict"], "eligible", r2)

    def test_wrong_grade(self):
        r = evaluate_eligibility("面向2024级本科生。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "ineligible")

    def test_unknown_when_profile_incomplete(self):
        p = Profile({"gender": "", "grade": "", "degree": "本科"})
        r = evaluate_eligibility("仅限女生。", p, NOW)
        self.assertEqual(r["verdict"], "unknown")
        self.assertIn("性别", r["missing"])

    def test_unknown_when_no_rule(self):
        r = evaluate_eligibility("表现优秀者均可报名。", make_profile(), NOW)
        self.assertEqual(r["verdict"], "unknown")

    def test_grade_level(self):
        self.assertEqual(make_profile(grade="2025").current_grade_level(NOW), 2)
        self.assertEqual(make_profile(grade="2023级").current_grade_level(NOW), 4)

    def test_completeness(self):
        c = make_profile(gpa=None, volunteer_hours=None).completeness()
        self.assertIn("绩点", c["missing"])
        self.assertIn("志愿时长", c["missing"])
        self.assertEqual(c["total"], 10)


if __name__ == "__main__":
    unittest.main()
