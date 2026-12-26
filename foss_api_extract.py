#!/usr/bin/env python3
"""
FOSS API Extractor (v8-py -- headless port of foss_api_extract.js for GitHub Actions).

foss_api_extract.js runs this same logic inside a logged-in browser tab, reading
the session's bearer token out of localStorage. This version logs in directly via
the same Authentication/Login JSON endpoint the web app uses (email+password,
token returned straight in the response body -- no browser needed) and then makes
the identical SelectClasses/v2 calls, so the output CSVs are byte-for-byte
compatible with what foss_api_extract.js produces.

Keep FALLBACK_SEASON_ID, STUDENTS, FACILITIES, and LEVEL_NAMES in sync with
foss_api_extract.js -- see the quarterly-maintenance section in WEEKLY_RUN.md.

Env vars required:
  FOSS_EMAIL     -- FOSS Family Accounts login email
  FOSS_PASSWORD  -- FOSS Family Accounts login password

Usage:
    python3 foss_api_extract.py <out_dir>
    python3 foss_api_extract.py <out_dir> --only ofallon,northglenn
"""
import argparse
import csv
import io
import json
import os
import re
import sys
from datetime import datetime

import requests

API_BASE = "https://api-account.fossswimschool.com/api"

# seasonId: SelectClasses/v2 does NOT auto-correct a stale seasonId -- it just
# echoes back whatever is sent, even for an ended season (returns 0 classes).
# get_current_season_id() below is a probe, not real discovery: bump this
# constant every quarter (see WEEKLY_RUN.md) or the pipeline will silently
# record zeros. Keep in sync with FALLBACK_SEASON_ID in foss_api_extract.js.
# FOSS_SEASON_ID (set in .github/workflows/refresh-foss.yml) overrides this, so
# the quarter can be switched from the workflow without a code change.
FALLBACK_SEASON_ID = int(os.environ.get("FOSS_SEASON_ID") or 129)  # Winter 2027; 100 = Fall 2026 (final Oct 11)
# ⚠ seasonIds are NOT always +1 per quarter: Winter 2027 is 129, while 101 is an
# empty "Winter 2026" placeholder. Read the real id from the seasonId the class
# search on account.fossswimschool.com sends (Find a class), not by incrementing.

# Standing student/level array: casts the widest net across all distinct levels
# so SelectClasses/v2 returns the FULL catalog per facility. Mirrors STUDENTS
# in foss_api_extract.js exactly.
STUDENTS = [
    {"studentId": 1223932, "levelId": 1}, {"studentId": 1223939, "levelId": 2}, {"studentId": 937269, "levelId": 3},
    {"studentId": 1223472, "levelId": 5}, {"studentId": 1223924, "levelId": 6}, {"studentId": 1223933, "levelId": 6},
    {"studentId": 1223475, "levelId": 6}, {"studentId": 657438, "levelId": 11}, {"studentId": 1223941, "levelId": 11},
    {"studentId": 1223940, "levelId": 12}, {"studentId": 1223934, "levelId": 10}, {"studentId": 326679, "levelId": 11},
    {"studentId": 1223485, "levelId": 18}, {"studentId": 1223925, "levelId": 14}, {"studentId": 1223947, "levelId": 17},
    {"studentId": 1223935, "levelId": 15}, {"studentId": 1223928, "levelId": 34}, {"studentId": 1223946, "levelId": 19},
    {"studentId": 1223936, "levelId": 33}, {"studentId": 289154, "levelId": 31}, {"studentId": 1223943, "levelId": 32},
    {"studentId": 1223942, "levelId": 30},
    {"studentId": 1223472, "levelId": 4}, {"studentId": 1223472, "levelId": 7}, {"studentId": 1223472, "levelId": 8},
    {"studentId": 1223472, "levelId": 9}, {"studentId": 1223472, "levelId": 13}, {"studentId": 1223472, "levelId": 16},
]

# facilityId -> dashboard slug. Mirrors FACILITIES in foss_api_extract.js.
FACILITIES = {
    5: "blaine", 2: "chanhassen", 31: "glenview", 8: "highland_park", 10: "lakeview",
    9: "libertyville", 3: "maple_grove", 12: "niles", 35: "northglenn", 18: "ofallon",
    23: "richfield", 1: "stlouispark", 22: "sun_prairie", 29: "western_springs",
    34: "westminster", 6: "woodbury", 11: "south_barrington", 4: "savage", 7: "st_paul",
    15: "elmwood_park", 16: "plymouth", 19: "fargo", 20: "ankeny", 21: "ballwin",
    24: "st_charles", 25: "vadnais_heights", 26: "rock_hill", 27: "burnsville",
    28: "creve_coeur", 30: "apple_valley", 32: "bolingbrook", 36: "castle_rock",
    37: "lone_tree", 38: "parker", 39: "otsego",
}

# levelId -> display name. Mirrors LEVEL_NAMES in foss_api_extract.js.
LEVEL_NAMES = {
    1: "Backfloat Baby 1 (BB1)", 2: "Backfloat Baby 2 (BB2)", 3: "Backfloat Baby 3 (BB3)", 4: "Backfloat Baby 4 (BB4)",
    5: "Little 1 (L1)", 6: "Little 2 (L2)", 7: "Little 3 (L3)", 8: "Little 4 (L4)",
    9: "Middle 1 (M1)", 10: "Middle 2 (M2)", 11: "Middle 3 (M3)", 12: "Middle 4 (M4)", 13: "Middle 5 (M5)",
    14: "Big 1 (B1)", 15: "Big 2 (B2)", 16: "Big 3 (B3)", 17: "Big 4 (B4)", 18: "Big 5 (B5)", 19: "Big 6 (B6)",
    33: "10+1 (10+1)", 34: "10+2 (10+2)",
    30: "Adult 1 (A1)", 31: "Adult 2 (A2)", 32: "Adult 3 (A3)",
}

WEEKLY_HEADER = ["Day", "Time", "Class Level", "Time Range", "Spots Left", "Total Capacity", "Enrolled", "Student:Teacher Ratio"]
CAMP_HEADER = ["Camp Name", "Date Range", "Days", "Time", "Class Level", "Time Range", "Spots Left", "Total Capacity", "Enrolled", "Student:Teacher Ratio"]


def login(email, password):
    r = requests.post(f"{API_BASE}/Authentication/Login", json={"email": email, "password": password}, timeout=20)
    r.raise_for_status()
    token = r.json().get("token")
    if not token:
        sys.exit("Login succeeded but response had no 'token' field")
    return token


def api_post(path, token, body):
    r = requests.post(
        f"{API_BASE}{path}",
        json=body,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()


def to12h(hms):
    h, m = str(hms).split(":")[:2]
    h, m = int(h), int(m)
    ap = "PM" if h >= 12 else "AM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {ap}"


def fmt_date(iso):
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(str(iso).split(".")[0])
    except ValueError:
        parts = str(iso).split("T")[0].split("-")
        return f"{parts[1]}/{parts[2]}" if len(parts) >= 3 else str(iso)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{months[d.month - 1]} {d.day}"


def is_preview(cls):
    s = " ".join(str(cls.get(k) or "") for k in ("sessionTypeCode", "sessionTypeCategory", "sessionName")).lower()
    return "preview" in s


def level_label(cls):
    preview = is_preview(cls)
    if cls.get("accessTypeCode") == "P":
        return "Preview Private (PRE)" if preview else "Private Lesson (PV)"
    nm = LEVEL_NAMES.get(cls.get("levelId"), f"Level {cls.get('levelId')}")
    return f"Preview {nm}" if preview else nm


def is_camp(cls):
    if cls.get("sessionTypeId") == 2:
        return True
    code = str(cls.get("sessionTypeCode") or "").lower()
    cat = str(cls.get("sessionTypeCategory") or "").lower()
    return "camp" in code or "camp" in cat


def camp_days(cls):
    days = cls.get("campWeekDays")
    if isinstance(days, list) and days:
        return "/".join(str(d)[:3] for d in days)
    return cls.get("classDay") or ""


def class_to_row(cls):
    total = cls.get("totalSlots")
    open_ = cls.get("availableSlots")
    enrolled = (total - open_) if (total is not None and open_ is not None) else ""
    ratio = f"{total}:1" if total is not None else ""
    tr = f"{to12h(cls.get('classStartTime'))} – {to12h(cls.get('classEndTime'))}"
    return {
        "Day": cls.get("classDay") or "",
        "Time": to12h(cls.get("classStartTime")),
        "Class Level": level_label(cls),
        "Time Range": tr,
        "Spots Left": open_ if open_ is not None else "",
        "Total Capacity": total if total is not None else "",
        "Enrolled": enrolled,
        "Student:Teacher Ratio": ratio,
    }


def camp_to_row(cls):
    total = cls.get("totalSlots")
    open_ = cls.get("availableSlots")
    enrolled = (total - open_) if (total is not None and open_ is not None) else ""
    ratio = f"{total}:1" if total is not None else ""
    tr = f"{to12h(cls.get('classStartTime'))} – {to12h(cls.get('classEndTime'))}"
    start, end = cls.get("startDate"), cls.get("endDate")
    date_range = f"{fmt_date(start)} – {fmt_date(end)}" if (start or end) else ""
    return {
        "Camp Name": cls.get("sessionName") or "4 Week Camp",
        "Date Range": date_range,
        "Days": camp_days(cls),
        "Time": to12h(cls.get("classStartTime")),
        "Class Level": level_label(cls),
        "Time Range": tr,
        "Spots Left": open_ if open_ is not None else "",
        "Total Capacity": total if total is not None else "",
        "Enrolled": enrolled,
        "Student:Teacher Ratio": ratio,
    }


def rows_to_csv(rows, header):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=header, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def probe_season_id(token, facility_id, season_id):
    body = {"facilityId": facility_id, "seasonId": season_id, "students": STUDENTS[:1]}
    resp = api_post("/Classes/SelectClasses/v2", token, body)
    types = resp.get("availableSessionTypes") or []
    weekly_open = any(t.get("sessionTypeCode") == "Once a Week" for t in types)
    return {
        "sid": resp.get("seasonId") or season_id,
        "quarter": resp.get("sessionQuarter"),
        "year": resp.get("sessionYear"),
        "weeklyOpen": weekly_open,
    }


def get_current_season_id(token, facility_id):
    try:
        r = probe_season_id(token, facility_id, FALLBACK_SEASON_ID)
    except Exception:
        return FALLBACK_SEASON_ID
    if r["weeklyOpen"]:
        print(f"[FOSS-API] Using seasonId {r['sid']} ({r['quarter']} {r['year']})")
        return r["sid"]
    print(f"[FOSS-API] WARNING: FALLBACK_SEASON_ID {FALLBACK_SEASON_ID} ({r['quarter']} {r['year']}) "
          "has weekly registration closed -- probing forward. Update FALLBACK_SEASON_ID!")
    for candidate in range(FALLBACK_SEASON_ID + 1, FALLBACK_SEASON_ID + 5):
        try:
            r2 = probe_season_id(token, facility_id, candidate)
        except Exception:
            continue
        if r2["weeklyOpen"]:
            print(f"[FOSS-API] Auto-recovered: using seasonId {r2['sid']} ({r2['quarter']} {r2['year']}) instead.")
            return r2["sid"]
    return FALLBACK_SEASON_ID


def extract_facility(token, facility_id, season_id):
    body = {"facilityId": facility_id, "seasonId": season_id, "students": STUDENTS}
    resp = api_post("/Classes/SelectClasses/v2", token, body)
    seen = set()
    weekly_rows, camp_rows = [], []
    preview_count = 0
    for student in resp.get("students") or []:
        for cls in student.get("classes") or []:
            cid = cls.get("classId")
            if cid in seen:
                continue
            seen.add(cid)
            if is_preview(cls):
                preview_count += 1
            if is_camp(cls):
                camp_rows.append(camp_to_row(cls))
            else:
                weekly_rows.append(class_to_row(cls))
    return {
        "facilityName": resp.get("facilityName"),
        "sessionQuarter": resp.get("sessionQuarter"),
        "sessionYear": resp.get("sessionYear"),
        "weeklyCount": len(weekly_rows),
        "campCount": len(camp_rows),
        "previewCount": preview_count,
        "csv": rows_to_csv(weekly_rows, WEEKLY_HEADER),
        "campCsv": rows_to_csv(camp_rows, CAMP_HEADER) if camp_rows else None,
    }



# ---------------------------------------------------------------------------
# FOSS Relay (accounts.fossswimschool.com) -- the new Family Account platform.
# On Dec 14 2026 FOSS moved the MO/IA locations (old facilityIds 18, 20, 21, 24,
# 26, 28) to Relay. The legacy API now answers SelectClasses/v2 for them with
# 400 {"detail":"Facility was not found."}, and Facilities/GetAll no longer lists
# them. Relay identifies locations by UUID and serves data over GraphQL:
#   POST https://accounts.fossswimschool.com/signin   {email, password, deviceName}
#        -> {authenticated, accessToken, refreshToken}
#   POST https://accounts.fossswimschool.com/graphql  Authorization: Bearer <accessToken>
# To add a location when FOSS migrates more states, add its slug -> Relay UUID
# here (list them with the public query
#   { getLocations(input:{fetchAll:true}) { ... on PaginatedLocations { items { id name } } } }).
# ---------------------------------------------------------------------------
RELAY_BASE = "https://accounts.fossswimschool.com"
RELAY_ACTIVE_STATUS_ID = "00000000-0000-0000-0001-000000000001"
RELAY_FACILITIES = {
    "ofallon": "00000000-0000-0000-0000-000000000080",
    "ankeny": "00000000-0000-0000-0000-000000000005",
    "ballwin": "00000000-0000-0000-0000-000000000077",
    "st_charles": "00000000-0000-0000-0000-000000000086",
    "rock_hill": "00000000-0000-0000-0000-000000000083",
    "creve_coeur": "00000000-0000-0000-0000-000000000008",
}
RELAY_SLUGS = set(RELAY_FACILITIES)

RELAY_Q_CURRENT_USER = "query GetCurrentUser { getCurrentUser { userId familyId } }"
RELAY_Q_FAMILY = """
query RelayFamily($familyId: UUID!) {
  getFamilyById(id: $familyId) {
    __typename
    ... on FamilyDetail {
      id
      locationId
      members(filter: { deletedAt: { isNull: true } }) { id }
    }
    ... on ValidationError { code message }
  }
}"""
RELAY_Q_ACTIVE_STATUS = """
query GetActiveStatusId {
  getStatuses(input: { filter: { name: { eqInsensitive: "active" } } }) { id }
}"""

# Mirrors the customer class-search query GetClassSearchSessions, plus the
# capacity / spotsTaken fields (which the Relay UI only asks for in employee
# views). If a customer token may not read those fields, the query is retried
# without them and capacity/enrolled are left blank rather than guessed.
def relay_sessions_query(with_capacity):
    cap = "\n            capacity\n            spotsTaken" if with_capacity else ""
    return """
query RelayClassSearchSessions($input: SessionsQueryInput, $classesFilter: SessionClassesFilter, $memberIds: [UUID!]!) {
  getSessions(input: $input) {
    __typename
    ... on PaginatedSessions {
      items {
        id
        internalName
        externalName
        startAt
        endAt
        sessionType { id name lessonType }
        classes(filter: $classesFilter, classSearch: true) {
          id
          name
          levelId
          startTime
          endTime
          days
          firstLessonDate
          availableSpotCount
          capacityStatus%s
          level { id name abbreviation }
          classType { id name }
          pricingForMembers(memberIds: $memberIds) { memberId }
        }
      }
    }
    ... on ValidationError { code message }
  }
}""" % cap


class RelayError(Exception):
    pass


def relay_login(email, password):
    r = requests.post(
        f"{RELAY_BASE}/signin",
        json={"email": email, "password": password, "deviceName": "FOFNIntel inventory collector"},
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        timeout=30,
    )
    try:
        data = r.json()
    except ValueError:
        data = {}
    if not r.ok or not data.get("authenticated") or not data.get("accessToken"):
        raise RelayError(f"Relay sign-in failed: HTTP {r.status_code} "
                         f"errorCode={data.get('errorCode')} message={data.get('message')}")
    return data["accessToken"]


def relay_gql(token, query, variables=None):
    """Returns (data, errors). Never logs the token."""
    r = requests.post(
        f"{RELAY_BASE}/graphql",
        json={"query": query, "variables": variables or {}},
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"},
        timeout=60,
    )
    if r.status_code in (401, 403):
        raise RelayError(f"Relay GraphQL HTTP {r.status_code}: {r.text[:300]}")
    try:
        payload = r.json()
    except ValueError:
        raise RelayError(f"Relay GraphQL HTTP {r.status_code}: non-JSON response {r.text[:300]}")
    return payload.get("data"), payload.get("errors") or []


def relay_err_text(errors):
    return "; ".join(str(e.get("message")) for e in errors)[:600]


DAY_NAMES = {d.lower(): d for d in ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")}
ABBR_TO_LEVEL = {}
for _lid, _nm in LEVEL_NAMES.items():
    _m = re.search(r"\(([^)]+)\)\s*$", _nm)
    if _m:
        ABBR_TO_LEVEL[_m.group(1).upper()] = _nm
        ABBR_TO_LEVEL[_m.group(1).replace("+", "").upper()] = _nm


def relay_level_label(cls):
    lvl = cls.get("level") or {}
    for key in (lvl.get("abbreviation"), lvl.get("name")):
        k = str(key or "").strip().upper()
        if k in ABBR_TO_LEVEL:
            return ABBR_TO_LEVEL[k]
    for nm in LEVEL_NAMES.values():
        if str(lvl.get("name") or "").strip().lower() == nm.split(" (")[0].lower():
            return nm
    return None


def relay_time_part(v):
    s = str(v or "")
    if "T" in s:
        s = s.split("T", 1)[1]
    return s


def relay_days(cls):
    days = cls.get("days") or []
    if isinstance(days, str):
        days = [days]
    return [DAY_NAMES.get(str(d).lower(), str(d).title()) for d in days]


def relay_counts(cls):
    """(spots_left, capacity, enrolled) -- None where Relay did not return the value."""
    left = cls.get("availableSpotCount")
    cap = cls.get("capacity")
    taken = cls.get("spotsTaken")
    if cap is None and taken is not None and left is not None:
        cap = taken + left
    if taken is None and cap is not None and left is not None:
        taken = cap - left
    if left is None and cap is not None and taken is not None:
        left = cap - taken
    return left, cap, taken


def relay_is_preview(session, cls):
    s = " ".join(str(x or "") for x in (session.get("internalName"), session.get("externalName"),
                                        (session.get("sessionType") or {}).get("name"),
                                        (cls.get("classType") or {}).get("name"), cls.get("name"))).lower()
    return "preview" in s


def relay_is_family_swim(session):
    """Family Swim sessions are not swim lessons and were never in the legacy
    SelectClasses/v2 catalog; including them adds large no-level capacity."""
    st = session.get("sessionType") or {}
    s = " ".join(str(x or "") for x in (st.get("name"), session.get("internalName"), session.get("externalName"))).lower()
    return "family swim" in s


def relay_is_camp(session):
    st = session.get("sessionType") or {}
    s = " ".join(str(x or "") for x in (st.get("name"), session.get("internalName"), session.get("externalName"))).lower()
    return "camp" in s


def relay_is_private(cls):
    s = " ".join(str(x or "") for x in ((cls.get("classType") or {}).get("name"), cls.get("name"))).lower()
    return "private" in s


def relay_class_level(session, cls):
    preview = relay_is_preview(session, cls)
    if relay_is_private(cls):
        return "Preview Private (PRE)" if preview else "Private Lesson (PV)"
    nm = relay_level_label(cls)
    if nm is None:
        lvl = cls.get("level") or {}
        nm = f"Level {lvl.get('abbreviation') or lvl.get('name') or cls.get('levelId')}"
    return f"Preview {nm}" if preview else nm


def relay_row_common(cls):
    left, cap, enrolled = relay_counts(cls)
    start, end = relay_time_part(cls.get("startTime")), relay_time_part(cls.get("endTime"))
    return left, cap, {
        "Time": to12h(start) if start else "",
        "Time Range": f"{to12h(start)} \u2013 {to12h(end)}" if start and end else "",
        "Spots Left": left if left is not None else "",
        "Total Capacity": cap if cap is not None else "",
        "Enrolled": enrolled if enrolled is not None else "",
        "Student:Teacher Ratio": f"{cap}:1" if cap is not None else "",
    }


# If more than this share of a location's classes come back without counts,
# treat it as a Relay outage / schema break and refuse to write the CSV.
RELAY_MISSING_COUNT_FAIL_RATIO = 0.10
RELAY_COUNTS_DIRNAME = "relay_last_counts"
REPO_DIR = os.path.dirname(os.path.abspath(__file__))


def relay_row_missing_counts(row):
    return row.get("Total Capacity") == "" or row.get("Enrolled") == ""


def relay_schedule_key(row, camp=False):
    if camp:
        return (
            str(row.get("Camp Name") or ""),
            str(row.get("Date Range") or ""),
            str(row.get("Days") or ""),
            str(row.get("Time") or ""),
            str(row.get("Class Level") or ""),
            str(row.get("Time Range") or ""),
        )
    return (
        str(row.get("Day") or ""),
        str(row.get("Time") or ""),
        str(row.get("Class Level") or ""),
        str(row.get("Time Range") or ""),
    )


def relay_apply_counts(row, left, cap, enrolled):
    if left is None and cap is not None and enrolled is not None:
        left = cap - enrolled
    row["Spots Left"] = left if left is not None else ""
    row["Total Capacity"] = cap if cap is not None else ""
    row["Enrolled"] = enrolled if enrolled is not None else ""
    row["Student:Teacher Ratio"] = f"{cap}:1" if cap is not None else ""
    return row


def relay_class_audit(session, cls):
    days = relay_days(cls)
    return {
        "id": cls.get("id"),
        "name": cls.get("name"),
        "classType": (cls.get("classType") or {}).get("name"),
        "session": session.get("externalName") or session.get("internalName"),
        "sessionType": (session.get("sessionType") or {}).get("name"),
        "status": cls.get("capacityStatus"),
        "level": relay_class_level(session, cls),
        "day": days[0] if days else "",
        "time": to12h(relay_time_part(cls.get("startTime"))) if cls.get("startTime") else "",
        "availableSpotCount": cls.get("availableSpotCount"),
        "capacity": cls.get("capacity"),
        "spotsTaken": cls.get("spotsTaken"),
    }


def relay_format_missing_class(audit):
    return (
        f"id={audit.get('id')} name={audit.get('name')!r} classType={audit.get('classType')!r} "
        f"session={audit.get('session')!r} sessionType={audit.get('sessionType')!r} "
        f"status={audit.get('status')!r} level={audit.get('level')!r} "
        f"day={audit.get('day')!r} time={audit.get('time')!r} "
        f"availableSpotCount={audit.get('availableSpotCount')!r} "
        f"capacity={audit.get('capacity')!r} spotsTaken={audit.get('spotsTaken')!r}"
    )


def _parse_int(v):
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _counts_from_mapping(src):
    cap = _parse_int(src.get("capacity", src.get("Total Capacity")))
    enrolled = _parse_int(src.get("enrolled", src.get("Enrolled")))
    left = _parse_int(src.get("spotsLeft", src.get("Spots Left")))
    if cap is None or enrolled is None:
        return None
    if left is None:
        left = cap - enrolled
    return {"spotsLeft": left, "capacity": cap, "enrolled": enrolled}


def load_relay_last_counts(slug, repo_dir=None):
    """Last-known counts keyed by class id, plus a schedule-key fallback index.

    Class-id history lives in relay_last_counts/<slug>.json after the first
    successful pull. Until that file exists, fall back to the location
    dashboard's RAW_DATA / CAMP_RAW_DATA (matched by day/time/level), which is
    the last real CSV written into the HTML.
    """
    repo_dir = repo_dir or REPO_DIR
    by_id, by_key = {}, {}
    sidecar = os.path.join(repo_dir, RELAY_COUNTS_DIRNAME, f"{slug}.json")
    if os.path.exists(sidecar):
        try:
            with open(sidecar, encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, ValueError):
            payload = {}
        for cid, rec in (payload.get("classes") or {}).items():
            counts = _counts_from_mapping(rec)
            if not counts:
                continue
            by_id[str(cid)] = counts
            camp = bool(rec.get("camp"))
            key = relay_schedule_key({
                "Camp Name": rec.get("campName"),
                "Date Range": rec.get("dateRange"),
                "Days": rec.get("days"),
                "Day": rec.get("day"),
                "Time": rec.get("time"),
                "Class Level": rec.get("classLevel"),
                "Time Range": rec.get("timeRange"),
            }, camp=camp)
            by_key.setdefault(key, counts)

    html_path = os.path.join(repo_dir, f"{slug}.html")
    if os.path.exists(html_path):
        try:
            html = open(html_path, encoding="utf-8").read()
        except OSError:
            html = ""
        for camp, pattern in (
            (False, r"const RAW_DATA = (\[.*?\]);"),
            (True, r"const CAMP_RAW_DATA = (\[.*?\]);"),
        ):
            m = re.search(pattern, html, re.S)
            if not m:
                continue
            try:
                rows = json.loads(m.group(1))
            except ValueError:
                continue
            for row in rows:
                counts = _counts_from_mapping(row)
                if not counts:
                    continue
                by_key.setdefault(relay_schedule_key(row, camp=camp), counts)
    return {"by_id": by_id, "by_key": by_key}


def save_relay_last_counts(slug, records, repo_dir=None):
    repo_dir = repo_dir or REPO_DIR
    out_dir = os.path.join(repo_dir, RELAY_COUNTS_DIRNAME)
    os.makedirs(out_dir, exist_ok=True)
    classes = {}
    for rec in records:
        row = rec["row"]
        counts = _counts_from_mapping(row)
        if not counts or not rec.get("id"):
            continue
        classes[str(rec["id"])] = {
            **counts,
            "camp": rec.get("camp", False),
            "campName": row.get("Camp Name"),
            "dateRange": row.get("Date Range"),
            "days": row.get("Days"),
            "day": row.get("Day"),
            "time": row.get("Time"),
            "classLevel": row.get("Class Level"),
            "timeRange": row.get("Time Range"),
            "name": rec.get("name"),
        }
    path = os.path.join(out_dir, f"{slug}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"slug": slug, "classes": classes}, f, indent=2, sort_keys=True)
        f.write("\n")
    return path


def relay_lookup_previous_counts(rec, previous):
    previous = previous or {}
    by_id = previous.get("by_id") or {}
    by_key = previous.get("by_key") or {}
    cid = rec.get("id")
    if cid is not None and str(cid) in by_id:
        return by_id[str(cid)], "class id"
    key = relay_schedule_key(rec["row"], camp=rec.get("camp", False))
    if key in by_key:
        return by_key[key], "schedule"
    return None, None


def relay_resolve_missing_counts(slug, records, n_classes, previous=None):
    """Carry forward a small number of blank-count classes; fail on a large share.

    Downstream turns blank capacity/enrolled into 0, so unresolved blanks are
    dropped rather than written. A large missing share still fails the location
    so a Relay outage cannot overwrite the dashboard with a partial catalog.
    """
    missing = [rec for rec in records if relay_row_missing_counts(rec["row"])]
    for rec in missing:
        print(f"[FOSS-RELAY] {slug}: class missing counts: {relay_format_missing_class(rec['audit'])}")
    if n_classes and (len(missing) / n_classes) > RELAY_MISSING_COUNT_FAIL_RATIO:
        raise RelayError(
            f"Relay did not return capacity/enrolled for {len(missing)}/{n_classes} classes at {slug} "
            f"(>{int(RELAY_MISSING_COUNT_FAIL_RATIO * 100)}%); CSV not written so the dashboard keeps its last real pull"
        )

    kept = []
    carried = skipped = 0
    for rec in records:
        if not relay_row_missing_counts(rec["row"]):
            kept.append(rec)
            continue
        prev, how = relay_lookup_previous_counts(rec, previous)
        if prev:
            relay_apply_counts(rec["row"], prev.get("spotsLeft"), prev["capacity"], prev["enrolled"])
            carried += 1
            print(
                f"[FOSS-RELAY] {slug}: WARNING carried forward last known counts for class "
                f"{rec.get('id')} ({rec['audit'].get('name')!r}) by {how}: "
                f"capacity={prev['capacity']} enrolled={prev['enrolled']} spotsLeft={prev.get('spotsLeft')}"
            )
            kept.append(rec)
        else:
            skipped += 1
            print(
                f"[FOSS-RELAY] {slug}: WARNING dropping class {rec.get('id')} "
                f"({rec['audit'].get('name')!r}) -- Relay returned no counts and no previous "
                f"capacity/enrolled was found; blanks are not written"
            )
    if missing:
        print(
            f"[FOSS-RELAY] {slug}: {len(missing)}/{n_classes} classes lacked counts; "
            f"carried forward {carried}, dropped {skipped}"
        )
    return kept


class RelaySession:
    """Lazily signs in to Relay once per run and caches family member ids."""

    def __init__(self, email, password):
        self.email, self.password = email, password
        self.token = None
        self.member_ids = None
        self.with_capacity = True
        self.capacity_note = None
        self.login_error = None

    def ensure(self):
        if self.token:
            return
        if self.login_error:
            raise RelayError(self.login_error)
        try:
            self._ensure()
        except RelayError as e:
            self.login_error = str(e)
            raise

    def _ensure(self):
        self.token = relay_login(self.email, self.password)
        print("[FOSS-RELAY] Signed in to Relay (accounts.fossswimschool.com)")
        data, errors = relay_gql(self.token, RELAY_Q_CURRENT_USER)
        user = (data or {}).get("getCurrentUser") or {}
        family_id = user.get("familyId")
        if not family_id:
            raise RelayError(f"Relay getCurrentUser returned no familyId ({relay_err_text(errors) or 'no errors'})")
        data, errors = relay_gql(self.token, RELAY_Q_FAMILY, {"familyId": family_id})
        fam = (data or {}).get("getFamilyById") or {}
        if fam.get("__typename") != "FamilyDetail":
            raise RelayError(f"Relay getFamilyById: {fam.get('__typename')} {fam.get('message') or ''} {relay_err_text(errors)}")
        self.member_ids = [m["id"] for m in fam.get("members") or [] if m.get("id")]
        print(f"[FOSS-RELAY] Family loaded: {len(self.member_ids)} member(s)")
        if not self.member_ids:
            raise RelayError("Relay family has no members; class search needs at least one memberId")

    def fetch_location(self, location_id):
        self.ensure()
        now = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
        variables = {
            "input": {
                "fetchAll": True, "classSearch": True, "now": now,
                "filter": {"activeFlag": {"eq": True}, "location": {"eq": location_id}},
                "sort": {"field": "externalName", "direction": "ASC"},
            },
            # No capacityStatus filter, so full classes are included too.
            "classesFilter": {
                "activeFlag": {"eq": True}, "now": now,
                "locationId": {"eq": location_id},
                "tokenRequiredFlag": {"eq": False},
            },
            "memberIds": self.member_ids,
        }
        data, errors = relay_gql(self.token, relay_sessions_query(self.with_capacity), variables)
        if self.with_capacity and errors and any(k in relay_err_text(errors).lower() for k in ("capacity", "spotstaken")):
            msg = relay_err_text(errors)
            print(f"[FOSS-RELAY] capacity/spotsTaken not readable with this login ({msg}); retrying without them")
            self.with_capacity = False
            self.capacity_note = msg
            data, errors = relay_gql(self.token, relay_sessions_query(False), variables)
        if errors:
            raise RelayError(f"Relay class search errors: {relay_err_text(errors)}")
        gs = (data or {}).get("getSessions") or {}
        if gs.get("__typename") != "PaginatedSessions":
            raise RelayError(f"Relay class search returned {gs.get('__typename')}: {gs.get('code')} {gs.get('message')}")
        return gs.get("items") or []


def relay_sessions_to_result(sessions, slug, previous=None):
    """Turn a Relay getSessions payload into dashboard CSVs.

    previous is the load_relay_last_counts() structure; tests can pass a stub.
    """
    records = []
    preview_count = 0
    seen = set()
    n_classes = 0
    have_cap = have_taken = have_left = 0
    unmapped_levels, session_desc = set(), []
    type_names = set()
    multi_day = 0
    excluded_family_swim = 0
    for sess in sessions:
        classes = sess.get("classes") or []
        if relay_is_family_swim(sess):
            excluded_family_swim += len(classes)
            continue
        st = sess.get("sessionType") or {}
        session_desc.append(f"{sess.get('externalName') or sess.get('internalName')} "
                            f"[{st.get('name')}/{st.get('lessonType')}] {str(sess.get('startAt'))[:10]}..{str(sess.get('endAt'))[:10]}: {len(classes)}")
        for cls in classes:
            cid = cls.get("id")
            if cid in seen:
                continue
            seen.add(cid)
            n_classes += 1
            type_names.add(f"{(cls.get('classType') or {}).get('name')}")
            if cls.get("capacity") is not None:
                have_cap += 1
            if cls.get("spotsTaken") is not None:
                have_taken += 1
            if cls.get("availableSpotCount") is not None:
                have_left += 1
            if relay_level_label(cls) is None and not relay_is_private(cls):
                lvl = cls.get("level") or {}
                unmapped_levels.add(f"{lvl.get('name')}|{lvl.get('abbreviation')}")
            if relay_is_preview(sess, cls):
                preview_count += 1
            left, cap, common = relay_row_common(cls)
            days = relay_days(cls)
            level = relay_class_level(sess, cls)
            camp = relay_is_camp(sess)
            if camp:
                start, end = sess.get("startAt"), sess.get("endAt")
                row = {
                    "Camp Name": sess.get("externalName") or sess.get("internalName") or "4 Week Camp",
                    "Date Range": f"{fmt_date(start)} \u2013 {fmt_date(end)}" if (start or end) else "",
                    "Days": "/".join(d[:3] for d in days),
                    "Class Level": level,
                    **common,
                }
            else:
                if len(days) > 1:
                    multi_day += 1
                row = {"Day": days[0] if days else "", "Class Level": level, **common}
            records.append({
                "id": cid,
                "name": cls.get("name"),
                "camp": camp,
                "row": row,
                "audit": relay_class_audit(sess, cls),
            })
    print(f"[FOSS-RELAY] {slug}: sessions -> " + ("; ".join(session_desc) or "none"))
    print(f"[FOSS-RELAY] {slug}: {n_classes} classes; fields returned: availableSpotCount {have_left}/{n_classes}, "
          f"capacity {have_cap}/{n_classes}, spotsTaken {have_taken}/{n_classes}; classTypes: {', '.join(sorted(type_names)) or 'none'}"
          + (f"; multi-day weekly classes: {multi_day}" if multi_day else "")
          + (f"; excluded {excluded_family_swim} Family Swim classes (not lessons)" if excluded_family_swim else ""))
    if unmapped_levels:
        print(f"[FOSS-RELAY] {slug}: WARNING unmapped levels: {sorted(unmapped_levels)}")
    records = relay_resolve_missing_counts(slug, records, n_classes, previous=previous)
    weekly_rows = [rec["row"] for rec in records if not rec["camp"]]
    camp_rows = [rec["row"] for rec in records if rec["camp"]]
    preview_count = sum(1 for rec in records if str(rec["row"].get("Class Level") or "").startswith("Preview"))
    return {
        "weeklyCount": len(weekly_rows),
        "campCount": len(camp_rows),
        "previewCount": preview_count,
        "csv": rows_to_csv(weekly_rows, WEEKLY_HEADER),
        "campCsv": rows_to_csv(camp_rows, CAMP_HEADER) if camp_rows else None,
        "sessionQuarter": "Relay",
        "sessionYear": "",
        "records": records,
    }


def relay_extract_facility(relay, slug, repo_dir=None):
    sessions = relay.fetch_location(RELAY_FACILITIES[slug])
    previous = load_relay_last_counts(slug, repo_dir=repo_dir)
    return relay_sessions_to_result(sessions, slug, previous=previous)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--only", default=None, help="comma-separated slugs to limit extraction to")
    a = ap.parse_args()

    email = os.environ.get("FOSS_EMAIL")
    password = os.environ.get("FOSS_PASSWORD")
    if not email or not password:
        sys.exit("FOSS_EMAIL and FOSS_PASSWORD must be set in the environment")

    os.makedirs(a.out_dir, exist_ok=True)

    only = set(a.only.split(",")) if a.only else None
    ids = [fid for fid, slug in FACILITIES.items() if not only or slug in only]
    if not ids:
        sys.exit("--only matched no known facility slugs")

    token = login(email, password)
    print("[FOSS-API] Logged in to the legacy Family Account API")

    legacy_ids = [fid for fid in ids if FACILITIES[fid] not in RELAY_SLUGS]
    season_id = get_current_season_id(token, legacy_ids[0]) if legacy_ids else None
    relay = RelaySession(email, password)
    relay_wanted = [FACILITIES[fid] for fid in ids if FACILITIES[fid] in RELAY_SLUGS]
    if relay_wanted:
        print(f"[FOSS-RELAY] {len(relay_wanted)} location(s) on Relay: {', '.join(relay_wanted)}")

    errors = []
    camp_locs = []
    for fid in ids:
        slug = FACILITIES[fid]
        try:
            if slug in RELAY_SLUGS:
                res = relay_extract_facility(relay, slug)
                save_relay_last_counts(slug, res.get("records") or [])
            else:
                res = extract_facility(token, fid, season_id)
        except Exception as e:
            errors.append((slug, str(e)))
            print(f"[FOSS-API] ERROR facility {fid} ({slug}): {e}")
            continue

        with open(os.path.join(a.out_dir, f"foss_api_csv_{slug}.csv"), "w", newline="") as f:
            f.write(res["csv"])
        if res["campCsv"]:
            with open(os.path.join(a.out_dir, f"foss_api_campcsv_{slug}.csv"), "w", newline="") as f:
                f.write(res["campCsv"])
            camp_locs.append(slug)

        print(f"[FOSS-API] {slug}: {res['weeklyCount']} weekly + {res['campCount']} camp classes, "
              f"{res['previewCount']} previews ({res['sessionQuarter']} {res['sessionYear']})")

    ok_count = len(ids) - len(errors)
    print(f"[FOSS-API] DONE. {ok_count}/{len(ids)} facilities, camps at {len(camp_locs)} "
          f"({', '.join(camp_locs) or 'none'}), {len(errors)} errors.")
    if errors:
        for slug, err in errors:
            print(f"  ERR {slug}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    main()
