import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from app.timeparse import extract_deadline, extract_event_time, find_dates

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 30, 10, 0, 0, tzinfo=TZ)


class DeadlineTests(unittest.TestCase):
    def test_full_datetime(self):
        r = extract_deadline("请于2026年12月31日17:00前将报名表发送至邮箱", NOW, "Asia/Shanghai")
        self.assertEqual(r["iso"], "2026-12-31T17:00:00+08:00")
        self.assertTrue(r["has_time"])

    def test_month_day_defaults_end_of_day(self):
        r = extract_deadline("报名截止时间：12月31日", NOW)
        self.assertEqual(r["iso"], "2026-12-31T23:59:00+08:00")

    def test_rollover_next_year(self):
        r = extract_deadline("请于1月5日前提交材料", NOW)
        self.assertEqual(r["iso"], "2027-01-05T23:59:00+08:00")

    def test_relative_day_afternoon(self):
        r = extract_deadline("截止到明天下午5点", NOW)
        self.assertEqual(r["iso"], "2026-12-31T17:00:00+08:00")

    def test_range_picks_end(self):
        r = extract_deadline("报名时间：12月1日至12月31日", NOW)
        self.assertEqual(r["iso"], "2026-12-31T23:59:00+08:00")

    def test_event_label_excluded(self):
        r = extract_deadline("活动时间：12月31日19:00，报名截止12月28日", NOW)
        self.assertEqual(r["iso"], "2026-12-28T23:59:00+08:00")

    def test_no_deadline(self):
        self.assertIsNone(extract_deadline("大家好，今天天气不错，晚上一起吃火锅", NOW))

    def test_weekday(self):
        # 2026-12-30 是周三；下周五 = 2027-01-08
        r = extract_deadline("请于下周五前完成", NOW)
        self.assertEqual(r["iso"], "2027-01-08T23:59:00+08:00")

    def test_event_time(self):
        ev = extract_event_time("讲座将于1月3日19:00在图书馆报告厅举行", NOW)
        self.assertEqual(ev, "2027-01-03T19:00:00+08:00")

    def test_find_dates_month_end(self):
        c = find_dates("请在本月底前完成", NOW)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0].dt.day, 31)


if __name__ == "__main__":
    unittest.main()
