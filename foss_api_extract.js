/* ============================================================================
 * FOSS API Extractor (v8 — API-based)
 * ----------------------------------------------------------------------------
 * Replaces the v7 DOM/modal-scraping approach. Calls the FOSS JSON API directly
 * using the logged-in session's bearer token. One POST per facility returns the
 * full class catalog (group + private) WITH live spot counts inline — no
 * dropdown switching, no level-setting, no modal clicking, no PV re-scan.
 *
 * HOW TO RUN (via Claude in Chrome on a logged-in FOSS tab):
 *   1. Inject this whole file with javascript_tool.
 *   2. Call:  await window.fossApiExtractAll()   // all repo facilities
 *      or:    await window.fossApiExtract([18,35]) // specific facilityIds
 *   3. Result is placed on window.fossApiResult = { csvByFacility, errors }
 *      and each facility's CSV is also in localStorage as foss_api_csv_<slug>.
 *
 * SECURITY: reads token from localStorage('ffa_access_token') at runtime.
 * The token is never logged or written to disk by this script.
 * ==========================================================================*/

(function () {
  var API_BASE = 'https://api-account.fossswimschool.com/api';
  var TOKEN_KEY = 'ffa_access_token';

  // --- seasonId: SelectClasses/v2 does NOT auto-correct a stale seasonId — it just
  //     echoes back whatever is sent, even for an ended season (returns 0 classes).
  //     getCurrentSeasonId() below is a probe, not real discovery: bump this constant
  //     every quarter (see WEEKLY_RUN.md) or the pipeline will silently record zeros.
  //     2026-08-05: 99 (Summer 2026) had ended; 100 (Fall 2026) is current.
  //     ⚠ 2026-10-27: ids are NOT always +1. Winter 2027 is 129; 101 is an empty
  //     "Winter 2026" placeholder. Take the id the site's class search sends.
  var FALLBACK_SEASON_ID = 129; // Winter 2027; 100 = Fall 2026 (final Oct 11)

  // --- Standing student/level array: casts the widest net across all distinct
  //     levels so SelectClasses/v2 returns the FULL catalog per facility.
  //     This is the constant that ELIMINATES manual level-setting. ----------
  var STUDENTS = [
    {studentId:1223932,levelId:1},{studentId:1223939,levelId:2},{studentId:937269,levelId:3},
    {studentId:1223472,levelId:5},{studentId:1223924,levelId:6},{studentId:1223933,levelId:6},
    {studentId:1223475,levelId:6},{studentId:657438,levelId:11},{studentId:1223941,levelId:11},
    {studentId:1223940,levelId:12},{studentId:1223934,levelId:10},{studentId:326679,levelId:11},
    {studentId:1223485,levelId:18},{studentId:1223925,levelId:14},{studentId:1223947,levelId:17},
    {studentId:1223935,levelId:15},{studentId:1223928,levelId:34},{studentId:1223946,levelId:19},
    {studentId:1223936,levelId:33},{studentId:289154,levelId:31},{studentId:1223943,levelId:32},
    {studentId:1223942,levelId:30},
    // --- FIX 2026-06-18: cover the FULL level ladder. SelectClasses/v2 only returns a
    //     level's full catalog when that levelId is explicitly requested; without these,
    //     M1(9), L3(7), L4(8), B3(16), BB4(4), M5(13) were almost entirely missing
    //     (e.g. Richfield was undercounting ~339 enrolled / 131 group classes).
    //     Duplicate studentId is fine — the API honors each entry's levelId independently.
    {studentId:1223472,levelId:4},{studentId:1223472,levelId:7},{studentId:1223472,levelId:8},
    {studentId:1223472,levelId:9},{studentId:1223472,levelId:13},{studentId:1223472,levelId:16}
  ];

  // --- facilityId -> dashboard slug (the 16 currently in FOFNIntel) ----------
  var FACILITIES = {
    5:'blaine', 2:'chanhassen', 31:'glenview', 8:'highland_park', 10:'lakeview',
    9:'libertyville', 3:'maple_grove', 12:'niles', 35:'northglenn', 18:'ofallon',
    23:'richfield', 1:'stlouispark', 22:'sun_prairie', 29:'western_springs',
    34:'westminster', 6:'woodbury', 11:'south_barrington', 4:'savage', 7:'st_paul', 15:'elmwood_park', 16:'plymouth', 19:'fargo', 20:'ankeny', 21:'ballwin', 24:'st_charles', 25:'vadnais_heights', 26:'rock_hill', 27:'burnsville', 28:'creve_coeur', 30:'apple_valley', 32:'bolingbrook', 36:'castle_rock', 37:'lone_tree', 38:'parker', 39:'otsego'
  };

  // --- levelId -> display name (CSV "Class Level"). MUST match the prefixes
  //     update_dashboard.py keys on: "Backfloat Baby","Little","Middle","Big",
  //     "10+","Adult". Private lessons are labeled separately via accessTypeCode.
  //     Format is "Name (CODE)" to match the v7 dashboards exactly
  //     (e.g. update_dashboard.py keys category off the name prefix).
  //     Source: GET /api/Levels/GetAll (24 levels).
  var LEVEL_NAMES = {
    1:'Backfloat Baby 1 (BB1)', 2:'Backfloat Baby 2 (BB2)', 3:'Backfloat Baby 3 (BB3)', 4:'Backfloat Baby 4 (BB4)',
    5:'Little 1 (L1)', 6:'Little 2 (L2)', 7:'Little 3 (L3)', 8:'Little 4 (L4)',
    9:'Middle 1 (M1)', 10:'Middle 2 (M2)', 11:'Middle 3 (M3)', 12:'Middle 4 (M4)', 13:'Middle 5 (M5)',
    14:'Big 1 (B1)', 15:'Big 2 (B2)', 16:'Big 3 (B3)', 17:'Big 4 (B4)', 18:'Big 5 (B5)', 19:'Big 6 (B6)',
    33:'10+1 (10+1)', 34:'10+2 (10+2)',
    30:'Adult 1 (A1)', 31:'Adult 2 (A2)', 32:'Adult 3 (A3)'
  };

  function token() {
    var t = localStorage.getItem(TOKEN_KEY);
    if (!t) throw new Error('No ' + TOKEN_KEY + ' in localStorage — not logged in?');
    return t;
  }

  function api(path, method, body) {
    return fetch(API_BASE + path, {
      method: method,
      headers: {
        'authorization': 'Bearer ' + token(),
        'content-type': 'application/json',
        'accept': 'application/json, text/plain, */*'
      },
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) {
      if (!r.ok) throw new Error(path + ' -> HTTP ' + r.status);
      return r.json();
    });
  }

  function to12h(hms) {
    // "16:00:00" -> "4:00 PM"
    var p = String(hms).split(':');
    var h = parseInt(p[0], 10), m = parseInt(p[1], 10);
    var ap = h >= 12 ? 'PM' : 'AM';
    var h12 = h % 12; if (h12 === 0) h12 = 12;
    return h12 + ':' + (m < 10 ? '0' : '') + m + ' ' + ap;
  }

  // Preview lessons (intro/trial classes) ride in the weekly catalog under
  // sessionType "Preview". Label them as their own levels ("Preview <level>")
  // so dashboards can track preview slots vs enrolled separately.
  function isPreview(cls) {
    var s = ((cls.sessionTypeCode || '') + ' ' + (cls.sessionTypeCategory || '') + ' ' +
             (cls.sessionName || '')).toLowerCase();
    return s.indexOf('preview') >= 0;
  }

  function levelLabel(cls) {
    var preview = isPreview(cls);
    if (cls.accessTypeCode === 'P') return preview ? 'Preview Private (PRE)' : 'Private Lesson (PV)';
    var nm = LEVEL_NAMES[cls.levelId] || ('Level ' + cls.levelId); // visible flag if unmapped
    return preview ? 'Preview ' + nm : nm;
  }

  // A class is a 4-Week Camp if sessionTypeId === 2 (sessionTypeCode "4 Week Camp",
  // sessionTypeCategory typically "Camp"/"FourWeekCamp"). Be tolerant of both.
  function isCamp(cls) {
    if (cls.sessionTypeId === 2) return true;
    var code = (cls.sessionTypeCode || '').toLowerCase();
    var cat  = (cls.sessionTypeCategory || '').toLowerCase();
    return code.indexOf('camp') >= 0 || cat.indexOf('camp') >= 0;
  }

  function fmtDate(iso) {
    // "2026-06-15T05:00:00" -> "Jun 15"
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d)) { var p = String(iso).split('T')[0].split('-'); return p[1] + '/' + p[2]; }
    var mo = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    return mo[d.getMonth()] + ' ' + d.getDate();
  }

  function campDays(cls) {
    // campWeekDays is an array like ["Monday","Wednesday"]; fall back to classDay.
    if (Array.isArray(cls.campWeekDays) && cls.campWeekDays.length) {
      return cls.campWeekDays.map(function (d) { return String(d).slice(0, 3); }).join('/');
    }
    return cls.classDay || '';
  }

  function classToRow(cls) {
    var total = (cls.totalSlots != null) ? cls.totalSlots : '';
    var open  = (cls.availableSlots != null) ? cls.availableSlots : '';
    var enrolled = (total !== '' && open !== '') ? (total - open) : '';
    var ratio = (total !== '') ? (total + ':1') : '';
    var tr = to12h(cls.classStartTime) + ' \u2013 ' + to12h(cls.classEndTime);
    return {
      'Day': cls.classDay || '',
      'Time': to12h(cls.classStartTime),
      'Class Level': levelLabel(cls),
      'Time Range': tr,
      'Spots Left': open,
      'Total Capacity': total,
      'Enrolled': enrolled,
      'Student:Teacher Ratio': ratio
    };
  }

  // Camp rows use a wider schema consumed by load_camp_csv() in update_dashboard.py:
  // Camp Name, Date Range, Days, Time, Class Level, Time Range, Spots Left,
  // Total Capacity, Enrolled, Student:Teacher Ratio
  function campToRow(cls) {
    var total = (cls.totalSlots != null) ? cls.totalSlots : '';
    var open  = (cls.availableSlots != null) ? cls.availableSlots : '';
    var enrolled = (total !== '' && open !== '') ? (total - open) : '';
    var ratio = (total !== '') ? (total + ':1') : '';
    var tr = to12h(cls.classStartTime) + ' \u2013 ' + to12h(cls.classEndTime);
    var dateRange = (cls.startDate || cls.endDate)
      ? (fmtDate(cls.startDate) + ' \u2013 ' + fmtDate(cls.endDate)) : '';
    return {
      'Camp Name': cls.sessionName || '4 Week Camp',
      'Date Range': dateRange,
      'Days': campDays(cls),
      'Time': to12h(cls.classStartTime),
      'Class Level': levelLabel(cls),
      'Time Range': tr,
      'Spots Left': open,
      'Total Capacity': total,
      'Enrolled': enrolled,
      'Student:Teacher Ratio': ratio
    };
  }

  function rowsToCsv(rows, hd) {
    var NL = String.fromCharCode(10);
    var lines = [hd.join(',')];
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i], vals = [];
      for (var h = 0; h < hd.length; h++) {
        var v = (r[hd[h]] != null) ? String(r[hd[h]]) : '';
        var e = v.replace(/"/g, '""');
        vals.push(e.indexOf(',') >= 0 ? ('"' + e + '"') : e);
      }
      lines.push(vals.join(','));
    }
    return lines.join(NL);
  }

  var WEEKLY_HEADER = ['Day','Time','Class Level','Time Range','Spots Left','Total Capacity','Enrolled','Student:Teacher Ratio'];
  var CAMP_HEADER = ['Camp Name','Date Range','Days','Time','Class Level','Time Range','Spots Left','Total Capacity','Enrolled','Student:Teacher Ratio'];

  function probeSeasonId(facilityId, seasonId) {
    var body = { facilityId: facilityId, seasonId: seasonId, students: STUDENTS.slice(0,1) };
    return api('/Classes/SelectClasses/v2', 'POST', body).then(function (resp) {
      // "Once a Week" absent from availableSessionTypes means this season's weekly
      // registration has closed (ended season) — a single leftover camp class can
      // still exist there, so classCount alone is NOT a reliable liveness signal.
      var types = resp.availableSessionTypes || [];
      var weeklyOpen = types.some(function (t) { return t.sessionTypeCode === 'Once a Week'; });
      return { sid: (resp && resp.seasonId) || seasonId, quarter: resp.sessionQuarter,
               year: resp.sessionYear, weeklyOpen: weeklyOpen };
    });
  }

  // SelectClasses/v2 does NOT auto-correct a stale/ended seasonId — it just echoes
  // it back (with weekly registration closed). So: probe FALLBACK_SEASON_ID first;
  // if its weekly registration is closed, walk forward up to 4 seasonIds looking for
  // the next live one and warn loudly (this self-heals a missed quarterly bump, but
  // FALLBACK_SEASON_ID should still be updated in the source — see the comment above
  // its declaration).
  function getCurrentSeasonId(facilityId) {
    return probeSeasonId(facilityId, FALLBACK_SEASON_ID).then(function (r) {
      if (r.weeklyOpen) {
        console.log('[FOSS-API] Using seasonId ' + r.sid + ' (' + r.quarter + ' ' + r.year + ')');
        return r.sid;
      }
      console.warn('[FOSS-API] WARNING: FALLBACK_SEASON_ID ' + FALLBACK_SEASON_ID +
                    ' (' + r.quarter + ' ' + r.year + ') has weekly registration closed — ' +
                    'probing forward. Update FALLBACK_SEASON_ID in foss_api_extract.js!');
      var chain = Promise.resolve(null);
      for (var i = 1; i <= 4; i++) {
        (function (candidate) {
          chain = chain.then(function (found) {
            if (found) return found;
            return probeSeasonId(facilityId, candidate).then(function (r2) {
              if (r2.weeklyOpen) {
                console.warn('[FOSS-API] Auto-recovered: using seasonId ' + r2.sid +
                            ' (' + r2.quarter + ' ' + r2.year + ') instead.');
                return r2.sid;
              }
              return null;
            });
          });
        })(FALLBACK_SEASON_ID + i);
      }
      return chain.then(function (found) { return found || FALLBACK_SEASON_ID; });
    }).catch(function () { return FALLBACK_SEASON_ID; });
  }

  function extractFacility(facilityId, seasonId) {
    var body = { facilityId: facilityId, seasonId: seasonId, students: STUDENTS };
    return api('/Classes/SelectClasses/v2', 'POST', body).then(function (resp) {
      // Dedup classes by classId across all students[] entries, then split
      // weekly (Once a Week + Preview) from 4-Week Camps.
      var seen = {}, weeklyRows = [], campRows = [], previewCount = 0;
      var students = resp.students || [];
      for (var s = 0; s < students.length; s++) {
        var classes = students[s].classes || [];
        for (var c = 0; c < classes.length; c++) {
          var cl = classes[c];
          if (seen[cl.classId]) continue;
          seen[cl.classId] = true;
          if (isPreview(cl)) previewCount++;
          if (isCamp(cl)) { campRows.push(campToRow(cl)); }
          else { weeklyRows.push(classToRow(cl)); }
        }
      }
      return {
        facilityId: facilityId,
        facilityName: resp.facilityName,
        sessionQuarter: resp.sessionQuarter,
        sessionYear: resp.sessionYear,
        availableSessionTypes: resp.availableSessionTypes || [],
        weeklyCount: weeklyRows.length,
        campCount: campRows.length,
        previewCount: previewCount,
        csv: rowsToCsv(weeklyRows, WEEKLY_HEADER),
        campCsv: campRows.length ? rowsToCsv(campRows, CAMP_HEADER) : null
      };
    });
  }


  // -------------------------------------------------------------------------
  // FOSS Relay (accounts.fossswimschool.com). Since Dec 14 2026 the MO/IA
  // locations (old facilityIds 18, 20, 21, 24, 26, 28) live on Relay, and the
  // legacy SelectClasses/v2 answers 400 "Facility was not found." for them.
  // Relay uses UUID locations + GraphQL. Keep RELAY_FACILITIES in sync with
  // foss_api_extract.py; add a slug -> Relay UUID here when more locations move.
  // Run this script on a signed-in https://accounts.fossswimschool.com tab: it
  // reads the Relay JWT from localStorage('foss_access_token'). On the legacy
  // account.fossswimschool.com tab that token is absent (and Relay is another
  // origin), so Relay locations are reported as errors there; the scheduled
  // GitHub Actions pull uses foss_api_extract.py, which signs in to Relay itself.
  // -------------------------------------------------------------------------
  var RELAY_BASE = 'https://accounts.fossswimschool.com';
  var RELAY_TOKEN_KEY = 'foss_access_token';
  var RELAY_FACILITIES = {
    'ofallon': '00000000-0000-0000-0000-000000000080',
    'ankeny': '00000000-0000-0000-0000-000000000005',
    'ballwin': '00000000-0000-0000-0000-000000000077',
    'st_charles': '00000000-0000-0000-0000-000000000086',
    'rock_hill': '00000000-0000-0000-0000-000000000083',
    'creve_coeur': '00000000-0000-0000-0000-000000000008'
  };

  var relayState = { memberIds: null, withCapacity: true };

  function relayToken() {
    var t = null;
    try { t = localStorage.getItem(RELAY_TOKEN_KEY); } catch (e) {}
    if (!t) throw new Error('No Relay token (' + RELAY_TOKEN_KEY + ') in this tab; run on a signed-in accounts.fossswimschool.com tab');
    return t;
  }

  function relayGql(query, variables) {
    return fetch(RELAY_BASE + '/graphql', {
      method: 'POST',
      headers: { 'authorization': 'Bearer ' + relayToken(), 'content-type': 'application/json', 'accept': 'application/json' },
      body: JSON.stringify({ query: query, variables: variables || {} })
    }).then(function (r) {
      if (r.status === 401 || r.status === 403) throw new Error('Relay GraphQL HTTP ' + r.status);
      return r.json();
    }).then(function (p) { return { data: p.data, errors: p.errors || [] }; });
  }

  function relayErrText(errors) {
    return errors.map(function (e) { return String(e.message); }).join('; ').slice(0, 600);
  }

  function relaySessionsQuery(withCapacity) {
    var cap = withCapacity ? '\n            capacity\n            spotsTaken' : '';
    return 'query RelayClassSearchSessions($input: SessionsQueryInput, $classesFilter: SessionClassesFilter, $memberIds: [UUID!]!) {\n' +
      '  getSessions(input: $input) {\n    __typename\n    ... on PaginatedSessions {\n      items {\n' +
      '        id\n        internalName\n        externalName\n        startAt\n        endAt\n        sessionType { id name lessonType }\n' +
      '        classes(filter: $classesFilter, classSearch: true) {\n          id\n          name\n          levelId\n          startTime\n          endTime\n          days\n          firstLessonDate\n' +
      '          availableSpotCount\n          capacityStatus' + cap + '\n          level { id name abbreviation }\n          classType { id name }\n          pricingForMembers(memberIds: $memberIds) { memberId }\n' +
      '        }\n      }\n    }\n    ... on ValidationError { code message }\n  }\n}';
  }

  function relayEnsureMembers() {
    if (relayState.memberIds) return Promise.resolve(relayState.memberIds);
    return relayGql('query GetCurrentUser { getCurrentUser { userId familyId } }').then(function (r) {
      var fam = r.data && r.data.getCurrentUser && r.data.getCurrentUser.familyId;
      if (!fam) throw new Error('Relay getCurrentUser returned no familyId ' + relayErrText(r.errors));
      return relayGql('query RelayFamily($familyId: UUID!) { getFamilyById(id: $familyId) { __typename ... on FamilyDetail { id members(filter: { deletedAt: { isNull: true } }) { id } } ... on ValidationError { code message } } }', { familyId: fam });
    }).then(function (r) {
      var f = r.data && r.data.getFamilyById;
      if (!f || f.__typename !== 'FamilyDetail') throw new Error('Relay getFamilyById failed ' + relayErrText(r.errors));
      relayState.memberIds = (f.members || []).map(function (m) { return m.id; }).filter(Boolean);
      if (!relayState.memberIds.length) throw new Error('Relay family has no members');
      console.log('[FOSS-RELAY] Family loaded: ' + relayState.memberIds.length + ' member(s)');
      return relayState.memberIds;
    });
  }

  function relayFetchLocation(locationId) {
    return relayEnsureMembers().then(function (memberIds) {
      var now = new Date().toISOString().replace(/\.\d+Z$/, 'Z');
      var vars = {
        input: { fetchAll: true, classSearch: true, now: now,
                 filter: { activeFlag: { eq: true }, location: { eq: locationId } },
                 sort: { field: 'externalName', direction: 'ASC' } },
        classesFilter: { activeFlag: { eq: true }, now: now, locationId: { eq: locationId }, tokenRequiredFlag: { eq: false } },
        memberIds: memberIds
      };
      return relayGql(relaySessionsQuery(relayState.withCapacity), vars).then(function (r) {
        if (relayState.withCapacity && r.errors.length && /capacity|spotstaken/i.test(relayErrText(r.errors))) {
          console.warn('[FOSS-RELAY] capacity/spotsTaken not readable (' + relayErrText(r.errors) + '); retrying without them');
          relayState.withCapacity = false;
          return relayGql(relaySessionsQuery(false), vars);
        }
        return r;
      }).then(function (r) {
        if (r.errors.length) throw new Error('Relay class search errors: ' + relayErrText(r.errors));
        var gs = (r.data && r.data.getSessions) || {};
        if (gs.__typename !== 'PaginatedSessions') throw new Error('Relay class search returned ' + gs.__typename + ': ' + (gs.message || ''));
        return gs.items || [];
      });
    });
  }

  var DAY_NAMES = { sunday: 'Sunday', monday: 'Monday', tuesday: 'Tuesday', wednesday: 'Wednesday', thursday: 'Thursday', friday: 'Friday', saturday: 'Saturday' };
  var ABBR_TO_LEVEL = {};
  Object.keys(LEVEL_NAMES).forEach(function (k) {
    var m = /\(([^)]+)\)\s*$/.exec(LEVEL_NAMES[k]);
    if (m) { ABBR_TO_LEVEL[m[1].toUpperCase()] = LEVEL_NAMES[k]; ABBR_TO_LEVEL[m[1].replace('+', '').toUpperCase()] = LEVEL_NAMES[k]; }
  });

  function relayLevelLabel(cls) {
    var lvl = cls.level || {};
    var keys = [lvl.abbreviation, lvl.name];
    for (var i = 0; i < keys.length; i++) {
      var k = String(keys[i] || '').trim().toUpperCase();
      if (ABBR_TO_LEVEL[k]) return ABBR_TO_LEVEL[k];
    }
    var ids = Object.keys(LEVEL_NAMES);
    for (var j = 0; j < ids.length; j++) {
      if (String(lvl.name || '').trim().toLowerCase() === LEVEL_NAMES[ids[j]].split(' (')[0].toLowerCase()) return LEVEL_NAMES[ids[j]];
    }
    return null;
  }

  function relayText(session, cls) {
    var st = session.sessionType || {};
    return [session.internalName, session.externalName, st.name, cls && cls.classType && cls.classType.name, cls && cls.name]
      .map(function (x) { return String(x || ''); }).join(' ').toLowerCase();
  }
  function relayIsPreview(session, cls) { return relayText(session, cls).indexOf('preview') >= 0; }
  // Family Swim sessions are not swim lessons and were never in the legacy catalog.
  function relayIsFamilySwim(session) {
    var st = session.sessionType || {};
    return [st.name, session.internalName, session.externalName].map(function (x) { return String(x || ''); }).join(' ').toLowerCase().indexOf('family swim') >= 0;
  }
  function relayIsCamp(session) {
    var st = session.sessionType || {};
    return [st.name, session.internalName, session.externalName].map(function (x) { return String(x || ''); }).join(' ').toLowerCase().indexOf('camp') >= 0;
  }
  function relayIsPrivate(cls) {
    return [cls.classType && cls.classType.name, cls.name].map(function (x) { return String(x || ''); }).join(' ').toLowerCase().indexOf('private') >= 0;
  }
  function relayClassLevel(session, cls) {
    var preview = relayIsPreview(session, cls);
    if (relayIsPrivate(cls)) return preview ? 'Preview Private (PRE)' : 'Private Lesson (PV)';
    var nm = relayLevelLabel(cls);
    if (nm === null) { var lvl = cls.level || {}; nm = 'Level ' + (lvl.abbreviation || lvl.name || cls.levelId); }
    return preview ? 'Preview ' + nm : nm;
  }
  function relayTimePart(v) { var s = String(v || ''); var i = s.indexOf('T'); return i >= 0 ? s.slice(i + 1) : s; }
  function relayDays(cls) {
    var d = cls.days || [];
    if (typeof d === 'string') d = [d];
    return d.map(function (x) { var s = String(x).toLowerCase(); return DAY_NAMES[s] || (s.charAt(0).toUpperCase() + s.slice(1)); });
  }
  function relayCounts(cls) {
    var left = cls.availableSpotCount != null ? cls.availableSpotCount : null;
    var cap = cls.capacity != null ? cls.capacity : null;
    var taken = cls.spotsTaken != null ? cls.spotsTaken : null;
    if (cap === null && taken !== null && left !== null) cap = taken + left;
    if (taken === null && cap !== null && left !== null) taken = cap - left;
    if (left === null && cap !== null && taken !== null) left = cap - taken;
    return { left: left, cap: cap, enrolled: taken };
  }
  function relayCommon(cls) {
    var c = relayCounts(cls);
    var start = relayTimePart(cls.startTime), end = relayTimePart(cls.endTime);
    return {
      'Time': start ? to12h(start) : '',
      'Time Range': (start && end) ? (to12h(start) + ' \u2013 ' + to12h(end)) : '',
      'Spots Left': c.left !== null ? c.left : '',
      'Total Capacity': c.cap !== null ? c.cap : '',
      'Enrolled': c.enrolled !== null ? c.enrolled : '',
      'Student:Teacher Ratio': c.cap !== null ? (c.cap + ':1') : ''
    };
  }

  var RELAY_MISSING_COUNT_FAIL_RATIO = 0.10;
  function relayScheduleKey(row, camp) {
    if (camp) return [row['Camp Name'], row['Date Range'], row['Days'], row['Time'], row['Class Level'], row['Time Range']].join('\t');
    return [row['Day'], row['Time'], row['Class Level'], row['Time Range']].join('\t');
  }
  function relayPreviousCountsByKey(slug) {
    var byKey = {};
    function ingest(csv, camp) {
      if (!csv) return;
      var lines = String(csv).split(/\r?\n/).filter(Boolean);
      if (lines.length < 2) return;
      var header = lines[0].split(',');
      for (var i = 1; i < lines.length; i++) {
        var cols = lines[i].split(','), row = {};
        for (var h = 0; h < header.length; h++) row[header[h]] = cols[h];
        if (row['Total Capacity'] === '' || row['Enrolled'] === '' || row['Total Capacity'] == null) continue;
        byKey[relayScheduleKey(row, camp)] = row;
      }
    }
    try { ingest(localStorage.getItem('foss_api_csv_' + slug), false); } catch (e) {}
    try { ingest(localStorage.getItem('foss_api_campcsv_' + slug), true); } catch (e) {}
    return byKey;
  }
  function relayResolveMissingCounts(slug, weeklyRows, campRows, n) {
    var missing = weeklyRows.concat(campRows).filter(function (r) { return r['Total Capacity'] === '' || r['Enrolled'] === ''; });
    missing.forEach(function (r) {
      var a = r._audit || {};
      console.log('[FOSS-RELAY] ' + slug + ': class missing counts: id=' + a.id + ' name=' + JSON.stringify(a.name) +
                  ' classType=' + JSON.stringify(a.classType) + ' session=' + JSON.stringify(a.session) +
                  ' sessionType=' + JSON.stringify(a.sessionType) + ' status=' + JSON.stringify(a.status) +
                  ' level=' + JSON.stringify(r['Class Level']));
    });
    if (n && (missing.length / n) > RELAY_MISSING_COUNT_FAIL_RATIO) {
      throw new Error('Relay did not return capacity/enrolled for ' + missing.length + '/' + n + ' classes at ' + slug +
                      ' (>' + Math.round(RELAY_MISSING_COUNT_FAIL_RATIO * 100) + '%); CSV not produced');
    }
    var prev = relayPreviousCountsByKey(slug);
    function keep(rows, camp) {
      var out = [], carried = 0, skipped = 0;
      rows.forEach(function (r) {
        if (r['Total Capacity'] !== '' && r['Enrolled'] !== '') { out.push(r); return; }
        var hit = prev[relayScheduleKey(r, camp)];
        if (hit) {
          r['Spots Left'] = hit['Spots Left'];
          r['Total Capacity'] = hit['Total Capacity'];
          r['Enrolled'] = hit['Enrolled'];
          r['Student:Teacher Ratio'] = hit['Student:Teacher Ratio'] || (hit['Total Capacity'] + ':1');
          carried++;
          console.log('[FOSS-RELAY] ' + slug + ': WARNING carried forward last known counts for class ' +
                      ((r._audit || {}).id) + ' by schedule');
          out.push(r);
        } else {
          skipped++;
          console.log('[FOSS-RELAY] ' + slug + ': WARNING dropping class ' + ((r._audit || {}).id) +
                      ' -- Relay returned no counts and no previous capacity/enrolled was found');
        }
      });
      return { rows: out, carried: carried, skipped: skipped };
    }
    var w = keep(weeklyRows, false), c = keep(campRows, true);
    if (missing.length) {
      console.log('[FOSS-RELAY] ' + slug + ': ' + missing.length + '/' + n + ' classes lacked counts; carried forward ' +
                  (w.carried + c.carried) + ', dropped ' + (w.skipped + c.skipped));
    }
    relayResolveMissingCounts.campRows = c.rows;
    return { weeklyRows: w.rows, campRows: c.rows };
  }

  function relayExtractFacility(slug) {
    return relayFetchLocation(RELAY_FACILITIES[slug]).then(function (sessions) {
      var weeklyRows = [], campRows = [], previewCount = 0, seen = {}, n = 0, haveCap = 0, haveTaken = 0, haveLeft = 0, desc = [], excludedFamilySwim = 0;
      sessions.forEach(function (sess) {
        var classes = sess.classes || [];
        if (relayIsFamilySwim(sess)) { excludedFamilySwim += classes.length; return; }
        var st = sess.sessionType || {};
        desc.push((sess.externalName || sess.internalName) + ' [' + st.name + '/' + st.lessonType + '] ' +
                  String(sess.startAt).slice(0, 10) + '..' + String(sess.endAt).slice(0, 10) + ': ' + classes.length);
        classes.forEach(function (cls) {
          if (seen[cls.id]) return;
          seen[cls.id] = true;
          n++;
          if (cls.capacity != null) haveCap++;
          if (cls.spotsTaken != null) haveTaken++;
          if (cls.availableSpotCount != null) haveLeft++;
          if (relayIsPreview(sess, cls)) previewCount++;
          var common = relayCommon(cls);
          var days = relayDays(cls);
          var level = relayClassLevel(sess, cls);
          var row;
          if (relayIsCamp(sess)) {
            row = { 'Camp Name': sess.externalName || sess.internalName || '4 Week Camp',
                    'Date Range': (sess.startAt || sess.endAt) ? (fmtDate(sess.startAt) + ' \u2013 ' + fmtDate(sess.endAt)) : '',
                    'Days': days.map(function (d) { return d.slice(0, 3); }).join('/'), 'Class Level': level };
            Object.keys(common).forEach(function (k) { row[k] = common[k]; });
            row._audit = { id: cls.id, name: cls.name, classType: (cls.classType || {}).name,
                           session: sess.externalName || sess.internalName, sessionType: st.name,
                           status: cls.capacityStatus, camp: true };
            campRows.push(row);
          } else {
            row = { 'Day': days[0] || '', 'Class Level': level };
            Object.keys(common).forEach(function (k) { row[k] = common[k]; });
            row._audit = { id: cls.id, name: cls.name, classType: (cls.classType || {}).name,
                           session: sess.externalName || sess.internalName, sessionType: st.name,
                           status: cls.capacityStatus, camp: false };
            weeklyRows.push(row);
          }
        });
      });
      console.log('[FOSS-RELAY] ' + slug + ': sessions -> ' + (desc.join('; ') || 'none'));
      console.log('[FOSS-RELAY] ' + slug + ': ' + n + ' classes; fields returned: availableSpotCount ' + haveLeft + '/' + n +
                  ', capacity ' + haveCap + '/' + n + ', spotsTaken ' + haveTaken + '/' + n + (excludedFamilySwim ? ('; excluded ' + excludedFamilySwim + ' Family Swim classes (not lessons)') : ''));
      var resolved = relayResolveMissingCounts(slug, weeklyRows, campRows, n);
      weeklyRows = resolved.weeklyRows;
      campRows = resolved.campRows;
      previewCount = weeklyRows.concat(campRows).filter(function (r) { return String(r['Class Level'] || '').indexOf('Preview') === 0; }).length;
      weeklyRows.forEach(function (r) { delete r._audit; });
      campRows.forEach(function (r) { delete r._audit; });
      return { weeklyCount: weeklyRows.length, campCount: campRows.length, previewCount: previewCount,
               facilityName: slug, sessionQuarter: 'Relay', sessionYear: '',
               csv: rowsToCsv(weeklyRows, WEEKLY_HEADER), campCsv: campRows.length ? rowsToCsv(campRows, CAMP_HEADER) : null };
    });
  }

  window.fossApiExtract = function (facilityIds) {
    var ids = facilityIds || Object.keys(FACILITIES).map(Number);
    var out = { csvByFacility: {}, campCsvByFacility: {}, meta: {}, errors: [] };
    var legacyIds = ids.filter(function (fid) { return !RELAY_FACILITIES[FACILITIES[fid]]; });
    var seasonP = legacyIds.length ? getCurrentSeasonId(legacyIds[0]) : Promise.resolve(null);
    return seasonP.then(function (seasonId) {
      var chain = Promise.resolve();
      ids.forEach(function (fid) {
        chain = chain.then(function () {
          var slugForFid = FACILITIES[fid];
          var p = RELAY_FACILITIES[slugForFid] ? relayExtractFacility(slugForFid) : extractFacility(fid, seasonId);
          return p.then(function (res) {
            var slug = FACILITIES[fid] || ('facility_' + fid);
            out.csvByFacility[slug] = res.csv;
            try { localStorage.setItem('foss_api_csv_' + slug, res.csv); } catch (e) {}
            if (res.campCsv) {
              out.campCsvByFacility[slug] = res.campCsv;
              try { localStorage.setItem('foss_api_campcsv_' + slug, res.campCsv); } catch (e) {}
            } else {
              // Clear any stale camp CSV from a prior run so dropped camps don't linger.
              try { localStorage.removeItem('foss_api_campcsv_' + slug); } catch (e) {}
            }
            out.meta[slug] = { facilityId: fid, name: res.facilityName,
                               quarter: res.sessionQuarter, year: res.sessionYear,
                               weekly: res.weeklyCount, camps: res.campCount,
                               previews: res.previewCount };
            console.log('[FOSS-API] ' + slug + ': ' + res.weeklyCount + ' weekly + ' +
                        res.campCount + ' camp classes, ' + res.previewCount +
                        ' previews (' + res.sessionQuarter + ' ' + res.sessionYear + ')');
          }).catch(function (err) {
            out.errors.push({ facilityId: fid, error: String(err) });
            console.log('[FOSS-API] ERROR facility ' + fid + ': ' + err);
          });
        });
      });
      return chain.then(function () {
        window.fossApiResult = out;
        var campLocs = Object.keys(out.campCsvByFacility);
        console.log('[FOSS-API] DONE. ' + Object.keys(out.csvByFacility).length +
                    ' facilities, camps at ' + campLocs.length + ' (' +
                    (campLocs.join(', ') || 'none') + '), ' + out.errors.length + ' errors.');
        return out;
      });
    });
  };

  window.fossApiExtractAll = function () { return window.fossApiExtract(null); };

  console.log('[FOSS-API] v8 loaded. Run: await window.fossApiExtractAll()');
})();
