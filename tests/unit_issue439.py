"""Issue #439: Data.Time calendar primitives, in isolated explicit zones."""
import cytest # from ./lib; must be first
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


# The Windows CRT uses US DST rules and does not parse POSIX rule suffixes.
DST_ZONE = 'EST5EDT' if sys.platform == 'win32' else 'EST5EDT,M3.2.0,M11.1.0'


SOURCE = '''import Data.Time
clock :: Int -> ClockTime
clock n = read ("CTime (" ++ show n ++ ")")
fields :: CalendarTime -> [Int]
fields t = [ctYear t, ctMonth t, ctDay t, ctHour t, ctMin t, ctSec t, ctTZ t]
utcRoundTrip :: Int -> Int
utcRoundTrip n = clockTimeToInt (toClockTime (toUTCTime (clock n)))
local :: Int -> IO [Int]
local n = do
  t <- toCalendarTime (clock n)
  return (fields t ++ [clockTimeToInt (toClockTime t)])
localZone :: IO Int
localZone = getLocalTime >>= return . ctTZ
fixed :: [Int]
fixed = map (clockTimeToInt . toClockTime)
  [CalendarTime 1969 12 31 23 59 59 0,
   CalendarTime 2000 2 29 0 0 0 0,
   CalendarTime 1970 1 1 5 30 0 19800,
   CalendarTime 1970 1 1 0 0 0 (-12600),
   CalendarTime 2024 11 3 1 30 0 (-14400),
   CalendarTime 2024 11 3 1 30 0 (-18000)]
months :: [Int]
months = map clockTimeToInt
  [addMonths 1 (clock 1706659200), addMonths (-1) (clock 1709251200),
   addMonths 13 (clock 1673740800),
   addMonths 1 (clock 1710053999), addMonths 1 (clock 1710054000)]
years :: [Int]
years = map clockTimeToInt
  [addYears 1 (clock 1709164800), addYears (-1) (clock 1709164800),
   addYears 4 (clock 951782400),
   addYears 1 (clock 1710053999), addYears 1 (clock 1710054000)]
comparisons :: [String]
comparisons = map show
  [compareCalendarTime (CalendarTime 1970 1 1 5 30 0 19800)
                       (CalendarTime 1970 1 1 0 0 0 0),
   compareCalendarTime (CalendarTime 2024 11 3 1 30 0 (-14400))
                       (CalendarTime 2024 11 3 1 30 0 (-18000)),
   compareCalendarTime (CalendarTime 1970 1 1 0 0 1 0)
                       (CalendarTime 1970 1 1 0 0 0 0),
   compareCalendarTime (CalendarTime 2024 3 10 1 59 59 (-18000))
                       (CalendarTime 2024 3 10 3 0 0 (-14400))]
'''

CHILD_SETUP = '''
import curry, hashlib, json, sys
source, path, requests = json.loads(sys.argv[1])
curry.path.insert(0, path)
module = curry.compile(source, name='Time439_' + hashlib.sha256(source.encode()).hexdigest()[:16])
'''

CHILD = CHILD_SETUP + '''
result = {}
for label, name, args in requests:
  try:
    goal = getattr(module, name)
    if args:
      goal = goal(*args)
    result[label] = curry.eval(goal).one()
  except curry.EvaluationError as error:
    result[label] = str(error)
print(json.dumps(result))
'''


class TestIssue439(cytest.TestCase):
  maxDiff = None

  def run_zone(self, zone, requests, child=CHILD):
    path = Path(__file__).resolve().parent / 'data/curry/libprims2'
    result = subprocess.run(
        [sys.executable, '-c', child, json.dumps([SOURCE, str(path), requests])],
        env=dict(os.environ, TZ=zone), capture_output=True, text=True, timeout=180)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    return json.loads(result.stdout)

  def test_utc_round_trip(self):
    # UTC arithmetic also works before the epoch, beyond 2038, and at year 0.
    # Include both sides of the spring gap and the two fall 01:30 instants.
    seconds = [-62167219200, -2203891200, -1, 0, 951782400, 1709251199,
               1710053999, 1710054000, 1730611800, 1730615400,
               2147483648, 4107542400]
    requests = [(str(n), 'utcRoundTrip', [n]) for n in seconds]
    for zone in ('UTC0', 'IST-5:30', DST_ZONE):
      with self.subTest(zone=zone):
        self.assertEqual(self.run_zone(zone, requests), {str(n): n for n in seconds})

  def test_calendar_arithmetic(self):
    requests = [(name, name, []) for name in ('fixed', 'months', 'years', 'comparisons')]
    expected = {
        'fixed': [-1, 951782400, 0, 12600, 1730611800, 1730615400],
        'months': [1709337600, 1706745600, 1707955200, 1712732399, 1712732400],
        'years': [1740787200, 1677628800, 1078012800, 1741589999, 1741590000],
        'comparisons': ['EQ', 'LT', 'GT', 'LT']}
    # The same carried offsets must win in every host zone.
    # Month/year additions use UTC dates on both sides of the March DST change:
    # 2024-03-10 06:59:59 and 07:00:00 become April 10 and March 10, 2025.
    for zone in ('UTC0', 'IST-5:30', DST_ZONE):
      with self.subTest(zone=zone):
        self.assertEqual(self.run_zone(zone, requests), expected)

  def check_local(self, zone, rows):
    requests = [(str(n), 'local', [n]) for n in rows]
    result = self.run_zone(zone, requests)
    self.assertEqual(result, {str(n): fields + [n] for n, fields in rows.items()})

  def test_local_utc(self):
    self.check_local('UTC0', {
        951782400: [2000, 2, 29, 0, 0, 0, 0],
        1709251199: [2024, 2, 29, 23, 59, 59, 0]})

  def test_get_local_time(self):
    self.assertEqual(self.run_zone('UTC0', [('getLocalTime', 'localZone', [])]),
                     {'getLocalTime': 0})

  @cytest.posix_only('POSIX libc shares the non-reentrant localtime buffer')
  def test_local_preserves_libc_buffer(self):
    result = self.run_zone('UTC0', [], CHILD_SETUP + '''
import ctypes
libc = ctypes.CDLL(None)
# The first nine fields of POSIX struct tm are ints; omit host extensions.
libc.localtime.argtypes = [ctypes.POINTER(ctypes.c_long)]
libc.localtime.restype = ctypes.POINTER(ctypes.c_int * 9)
# Finish module initialization before retaining libc's buffer.
curry.eval(module.local(1709251199)).one()
stamp = ctypes.c_long(0)
buffer = libc.localtime(ctypes.byref(stamp))
assert buffer
before = list(buffer.contents)
value = curry.eval(module.local(1709251199)).one()
print(json.dumps([before, list(buffer.contents), value]))
''')
    before, after, value = result
    self.assertEqual(value, [2024, 2, 29, 23, 59, 59, 0, 1709251199])
    self.assertEqual(after, before, 'conversion overwrote libc shared storage')

  def test_local_zone_change(self):
    result = self.run_zone('UTC0', [], CHILD_SETUP + '''
import os
result = []
for zone in ('UTC0', 'IST-5:30', 'UTC0'):
  os.environ['TZ'] = zone
  result.append(curry.eval(module.local(1709251199)).one())
print(json.dumps(result))
''')
    utc = [2024, 2, 29, 23, 59, 59, 0, 1709251199]
    local = [2024, 3, 1, 5, 29, 59, 19800, 1709251199]
    self.assertEqual(result, [utc, local, utc])

  def test_local_dst(self):
    self.check_local(DST_ZONE, {
        1710053999: [2024, 3, 10, 1, 59, 59, -18000],
        1710054000: [2024, 3, 10, 3, 0, 0, -14400],
        1730611800: [2024, 11, 3, 1, 30, 0, -14400],
        1730615400: [2024, 11, 3, 1, 30, 0, -18000]})

  def test_local_half_hour(self):
    self.check_local('IST-5:30', {
        1709231400: [2024, 3, 1, 0, 0, 0, 19800],
        1709251199: [2024, 3, 1, 5, 29, 59, 19800]})


if __name__ == '__main__':
  unittest.main()
