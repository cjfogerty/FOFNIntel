#!/usr/bin/env python3
"""Relay extract: a few blank-count classes must not freeze a location CSV."""
import csv
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import foss_api_extract as foss  # noqa: E402


def _cls(cid, name, *, cap=4, left=1, taken=3, start="09:00:00", end="09:30:00",
         days=None, class_type="Group", status="Open", level_abbr="L1"):
    payload = {
        "id": cid,
        "name": name,
        "levelId": 5,
        "startTime": start,
        "endTime": end,
        "days": days or ["Monday"],
        "availableSpotCount": left,
        "capacity": cap,
        "spotsTaken": taken,
        "capacityStatus": status,
        "level": {"id": 5, "name": "Little 1", "abbreviation": level_abbr},
        "classType": {"id": 1, "name": class_type},
    }
    return payload


def _preview(cid, name, **kwargs):
    kwargs.setdefault("class_type", "Group")
    kwargs.setdefault("level_abbr", None)
    cls = _cls(cid, name, **kwargs)
    cls["level"] = {"id": None, "name": None, "abbreviation": None}
    cls["levelId"] = None
    return cls


def _blank_counts(cls):
    cls = dict(cls)
    cls["availableSpotCount"] = None
    cls["capacity"] = None
    cls["spotsTaken"] = None
    cls["capacityStatus"] = None
    return cls


def _session(name, classes, session_type="Once a Week", lesson_type="multi"):
    return {
        "id": name,
        "internalName": name,
        "externalName": name,
        "startAt": "2026-11-30T00:00:00Z",
        "endAt": "2027-03-05T00:00:00Z",
        "sessionType": {"id": session_type, "name": session_type, "lessonType": lesson_type},
        "classes": classes,
    }


def _csv_rows(csv_text):
    return list(csv.DictReader(io.StringIO(csv_text)))


class RelayMissingCountTests(unittest.TestCase):
    def test_complete_counts_write_csv(self):
        sessions = [_session("Winter 2027 Once a Week", [
            _cls("c1", "L1 Mon 9"),
            _cls("c2", "L1 Mon 10", start="10:00:00", end="10:30:00"),
        ])]
        res = foss.relay_sessions_to_result(sessions, "ofallon", previous={"by_id": {}, "by_key": {}})
        rows = _csv_rows(res["csv"])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["Total Capacity"] and r["Enrolled"] for r in rows))

    def test_few_missing_counts_are_logged_and_carried_forward_by_class_id(self):
        weekly = [_cls(f"w{i}", f"Weekly {i}", start=f"{8+i:02d}:00:00", end=f"{8+i:02d}:30:00")
                  for i in range(19)]
        preview = _blank_counts(_preview("p1", "Preview Sat 10:30", start="10:30:00",
                                         end="11:00:00", days=["Saturday"]))
        sessions = [
            _session("Winter 2027 Once a Week", weekly),
            _session("Winter 2027 Preview Lessons", [preview],
                     session_type="Preview Lesson", lesson_type="single"),
        ]
        previous = {
            "by_id": {"p1": {"capacity": 3, "enrolled": 2, "spotsLeft": 1}},
            "by_key": {},
        }
        with mock.patch("builtins.print") as printed:
            res = foss.relay_sessions_to_result(sessions, "ofallon", previous=previous)
        log = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("class missing counts:", log)
        self.assertIn("id=p1", log)
        self.assertIn("name='Preview Sat 10:30'", log)
        self.assertIn("classType='Group'", log)
        self.assertIn("session='Winter 2027 Preview Lessons'", log)
        self.assertIn("sessionType='Preview Lesson'", log)
        self.assertIn("carried forward last known counts for class p1", log)
        rows = _csv_rows(res["csv"])
        self.assertEqual(len(rows), 20)
        preview_rows = [r for r in rows if r["Class Level"].startswith("Preview")]
        self.assertEqual(len(preview_rows), 1)
        self.assertEqual(preview_rows[0]["Total Capacity"], "3")
        self.assertEqual(preview_rows[0]["Enrolled"], "2")
        self.assertEqual(preview_rows[0]["Spots Left"], "1")
        self.assertNotIn("", [preview_rows[0]["Total Capacity"], preview_rows[0]["Enrolled"]])

    def test_missing_counts_can_bootstrap_from_dashboard_schedule_match(self):
        weekly = [_cls(f"w{i}", f"Weekly {i}", start=f"{8+i:02d}:00:00", end=f"{8+i:02d}:30:00")
                  for i in range(9)]
        preview = _blank_counts(_preview("p-new", "Preview Sat 10:30", start="10:30:00",
                                         end="11:00:00", days=["Saturday"]))
        sessions = [
            _session("Winter 2027 Once a Week", weekly),
            _session("Winter 2027 Preview Lessons", [preview],
                     session_type="Preview Lesson", lesson_type="single"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            html = """
            <html><script>
            const RAW_DATA = [
              {"Day": "Saturday", "Time": "10:30 AM", "Class Level": "Preview Level None",
               "Time Range": "10:30 AM – 11:00 AM", "Spots Left": 3, "Total Capacity": 3,
               "Enrolled": 0, "Student:Teacher Ratio": "3:1"}
            ];
            const CAMP_RAW_DATA = [];
            </script></html>
            """
            with open(os.path.join(tmp, "ofallon.html"), "w", encoding="utf-8") as f:
                f.write(html)
            previous = foss.load_relay_last_counts("ofallon", repo_dir=tmp)
            res = foss.relay_sessions_to_result(sessions, "ofallon", previous=previous)
        preview_rows = [r for r in _csv_rows(res["csv"]) if r["Class Level"].startswith("Preview")]
        self.assertEqual(preview_rows[0]["Total Capacity"], "3")
        self.assertEqual(preview_rows[0]["Enrolled"], "0")

    def test_unresolved_blank_counts_are_dropped_not_written_as_zero(self):
        weekly = [_cls(f"w{i}", f"Weekly {i}", start=f"{8+i:02d}:00:00", end=f"{8+i:02d}:30:00")
                  for i in range(19)]
        preview = _blank_counts(_preview("p-missing", "Brand new preview"))
        sessions = [
            _session("Winter 2027 Once a Week", weekly),
            _session("Winter 2027 Preview Lessons", [preview],
                     session_type="Preview Lesson", lesson_type="single"),
        ]
        res = foss.relay_sessions_to_result(sessions, "ofallon", previous={"by_id": {}, "by_key": {}})
        rows = _csv_rows(res["csv"])
        self.assertEqual(len(rows), 19)
        self.assertFalse(any(r["Class Level"].startswith("Preview") for r in rows))
        self.assertTrue(all(r["Total Capacity"] != "" and r["Enrolled"] != "" for r in rows))
        self.assertFalse(any(r["Total Capacity"] == "0" and r["Enrolled"] == "0" for r in rows
                             if r["Class Level"].startswith("Preview")))

    def test_more_than_ten_percent_missing_still_fails_location(self):
        weekly = [_cls(f"w{i}", f"Weekly {i}", start=f"{8+(i%10):02d}:00:00",
                       end=f"{8+(i%10):02d}:30:00") for i in range(8)]
        blanks = [_blank_counts(_cls(f"b{i}", f"Blank {i}", start="16:00:00", end="16:30:00"))
                  for i in range(2)]
        sessions = [_session("Winter 2027 Once a Week", weekly + blanks)]
        previous = {
            "by_id": {f"b{i}": {"capacity": 4, "enrolled": 1, "spotsLeft": 3} for i in range(2)},
            "by_key": {},
        }
        with self.assertRaises(foss.RelayError) as ctx:
            foss.relay_sessions_to_result(sessions, "ofallon", previous=previous)
        self.assertIn("2/10", str(ctx.exception))
        self.assertIn(">10%", str(ctx.exception))
        self.assertIn("CSV not written", str(ctx.exception))

    def test_exactly_ten_percent_missing_is_allowed(self):
        weekly = [_cls(f"w{i}", f"Weekly {i}", start=f"{8+(i%10):02d}:{(i%2)*30:02d}:00",
                       end=f"{8+(i%10):02d}:{(i%2)*30+30:02d}:00") for i in range(9)]
        blank = _blank_counts(_preview("p1", "Preview", start="10:30:00", end="11:00:00",
                                       days=["Saturday"]))
        sessions = [
            _session("Winter 2027 Once a Week", weekly),
            _session("Winter 2027 Preview Lessons", [blank],
                     session_type="Preview Lesson", lesson_type="single"),
        ]
        previous = {"by_id": {"p1": {"capacity": 3, "enrolled": 1, "spotsLeft": 2}}, "by_key": {}}
        res = foss.relay_sessions_to_result(sessions, "ofallon", previous=previous)
        self.assertEqual(len(_csv_rows(res["csv"])), 10)


if __name__ == "__main__":
    unittest.main()
