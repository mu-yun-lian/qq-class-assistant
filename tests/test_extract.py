import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from app import extract as ex

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 30, 10, 0, 0, tzinfo=TZ)


def items(text, **kw):
    return ex.extract_items(text, now=NOW, tz_name="Asia/Shanghai", **kw)


class ClassifyTests(unittest.TestCase):
    def test_online_poetry(self):
        text = (
            "关于开展“诗韵青春”线上诗词学习打卡活动的通知\n各位同学：请于12月31日24:00前登录学习通完成诗词打卡，"
            "完成可获得第二课堂学分0.5分。报名链接：https://example.com/poem"
        )
        got = items(text, extra_links=[])
        self.assertEqual(len(got), 1)
        it = got[0]
        self.assertEqual(it["kind"], "online_task")
        self.assertEqual(it["mode"], "online")
        self.assertIn("学分", it["benefits"])
        self.assertEqual(it["links"], ["https://example.com/poem"])
        self.assertEqual(it["deadline"], "2026-12-31T23:59:00+08:00")
        self.assertIn("诗词", it["title"])

    def test_offline_lecture(self):
        text = "【学术讲座】人工智能前沿讲座将于1月3日19:00在图书馆报告厅举行，请同学们积极参加。"
        got = items(text)
        self.assertEqual(got[0]["kind"], "offline_event")
        self.assertEqual(got[0]["mode"], "offline")
        self.assertEqual(got[0]["event_time"], "2027-01-03T19:00:00+08:00")

    def test_qualification(self):
        text = (
            "关于评选2025-2026学年国家奖学金的通知\n面向全日制本科在校生，成绩排名前10%，请于1月8日前提交申请表和成绩单。"
        )
        got = items(text)
        self.assertEqual(got[0]["kind"], "qualification")
        self.assertEqual(got[0]["deadline"], "2027-01-08T23:59:00+08:00")
        self.assertIn("申请表", got[0]["materials"])
        self.assertIn("成绩单", got[0]["materials"])
        self.assertIn("成绩排名前10%", got[0]["eligibility"])

    def test_competition(self):
        text = "2026年全国大学生数学建模竞赛报名通知：请于2027年1月10日前完成报名。"
        got = items(text)
        self.assertEqual(got[0]["kind"], "competition")
        self.assertEqual(got[0]["deadline"], "2027-01-10T23:59:00+08:00")

    def test_admin(self):
        text = "关于期末评教工作的通知：请于1月5日前完成本学期评教，未评教将影响成绩查询。"
        got = items(text)
        self.assertEqual(got[0]["kind"], "admin")
        self.assertEqual(got[0]["deadline"], "2027-01-05T23:59:00+08:00")

    def test_noise_ignored(self):
        for t in ("收到", "好的", "哈哈哈哈", "谢谢老师", "[图片]"):
            self.assertEqual(items(t), [], t)

    def test_attendance_checkin_is_admin_not_autotask(self):
        got = items("下午上课打卡 https://m.q.qq.com/a/s/27575e6aa62e4ed6ba2da499bfe467ab")
        self.assertEqual(got[0]["kind"], "admin")

    def test_social_share_ignored(self):
        t = "6.99 复制打开抖音，看看【江西师范大学数字产业学院的作品】# 迎新晚会 https://v.douyin.com/xxxx/"
        self.assertEqual(items(t), [])
        t2 = "通知：\n各位同学，以上是我们的元旦晚会视频，大家可以点击浏览。同时关注学院官方抖音账号～也可以转发给同学朋友家长。"
        self.assertEqual(items(t2), [])

    def test_generic_title_skipped(self):
        text = (
            "通知：各位同学\n请查收2026年度江西师范大学优秀青年志愿者评选结果公示，"
            "如有出入，请于12月30日20:00前按格式反馈至院青协主席处。"
        )
        got = items(text)
        self.assertEqual(len(got), 1)
        self.assertNotEqual(got[0]["title"], "通知：各位同学")
        self.assertTrue(got[0]["title"].startswith("请查收"), got[0]["title"])
        self.assertEqual(got[0]["kind"], "admin")

    def test_result_feedback_notice_is_admin(self):
        text = (
            "请查收2026年度江西师范大学优秀青年志愿服务队及优秀青年志愿者评选结果公示，并同步核对团队信息和名单。"
            "如有出入，请于12月30日20:00前按原文—更正后格式反馈至院青协主席处。"
        )
        got = items(text)
        self.assertEqual(got[0]["kind"], "admin")
        self.assertEqual(got[0]["deadline"], "2026-12-30T20:00:00+08:00")

    def test_course_assignment_is_admin(self):
        t = "创新创业课程期末材料是一份创业计划书，每位同学都要交，时间截止1月1号，逾期不候。"
        got = items(t)
        self.assertEqual(got[0]["kind"], "admin")

    def test_join_groups_extracted(self):
        t = "关于开展线上诗词学习打卡活动的通知：请于12月31日前登录学习通完成打卡，并加入活动QQ群：123456789 获取资料。"
        got = items(t)
        self.assertEqual(got[0]["kind"], "online_task")
        self.assertEqual(got[0]["join_groups"][0]["group_id"], "123456789")
        t2 = "线上征文活动通知：请于12月31日前报名，联系人电话：13800138000。"
        got2 = items(t2)
        self.assertEqual(got2[0]["join_groups"], [])
        t3 = "线上诗词打卡活动，请扫码进群，截止12月31日。"
        got3 = items(t3)
        self.assertEqual(got3[0]["join_groups"][0]["group_id"], "")
        self.assertIn("扫码", got3[0]["join_groups"][0]["context"])

    def test_key_stable_and_different(self):
        t = "关于举办线上诗词打卡活动的通知，12月31日前完成。"
        a = items(t)[0]["item_key"]
        b = items(t)[0]["item_key"]
        self.assertEqual(a, b)
        c = items("关于举办线下志愿服活动的通知，12月31日前集合。")[0]["item_key"]
        self.assertNotEqual(a, c)


if __name__ == "__main__":
    unittest.main()
