"""Desk dashboard for a Kindle 10th gen (600x800, 16 grays).

Runs on GitHub Actions every 30 minutes. Pulls:
  - weather from Open-Meteo (free, no key)
  - today's agenda from your Google Calendar's secret iCal address (GCAL_ICS_URL)
  - Todoist tasks due today/overdue and tomorrow (TODOIST_TOKEN)
and draws site/<DASH_FILE>, which GitHub Pages then publishes.
"""
import datetime as dt
import math
import os
import re
import sys
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

# ------------------------------------------------------------------ settings
TZ = ZoneInfo("America/New_York")
PLACE = "Greer, SC"
LAT, LON = 34.94, -82.23           # city-level location for the forecast
FONT_PATH = os.environ.get("FONT_PATH", "DMSans.ttf")
OUT_DIR = "site"
OUT_NAME = os.environ.get("DASH_FILE", "dash.png")

S = 2                               # draw at 2x, shrink at the end for crisp edges
W, H = 600 * S, 800 * S
M = 36 * S                          # side margin
BLACK, DARK, MID, LIGHT, RULE = 0, 40, 110, 170, 205

now = dt.datetime.now(TZ)
today = now.date()
tomorrow = today + dt.timedelta(days=1)

# ------------------------------------------------------------------ data
def get_weather():
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": LAT, "longitude": LON,
                "current": "temperature_2m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
                "temperature_unit": "fahrenheit",
                "timezone": "America/New_York",
                "forecast_days": 1,
            },
            timeout=20,
        )
        r.raise_for_status()
        j = r.json()
        return {
            "temp": round(j["current"]["temperature_2m"]),
            "code": j["current"]["weather_code"],
            "hi": round(j["daily"]["temperature_2m_max"][0]),
            "lo": round(j["daily"]["temperature_2m_min"][0]),
            "rain": j["daily"]["precipitation_probability_max"][0] or 0,
        }
    except Exception as e:
        print("weather failed:", e, file=sys.stderr)
        return None


def weather_text(code):
    if code == 0: return "Clear", "sun"
    if code in (1, 2): return ("Mostly sunny" if code == 1 else "Partly cloudy"), "partly"
    if code == 3: return "Cloudy", "cloud"
    if code in (45, 48): return "Foggy", "fog"
    if code in (51, 53, 55, 56, 57): return "Drizzle", "rain"
    if code in (61, 63, 65, 66, 67, 80, 81, 82): return "Rain", "rain"
    if code in (71, 73, 75, 77, 85, 86): return "Snow", "snow"
    if code in (95, 96, 99): return "Storms", "storm"
    return "", "cloud"


def get_events():
    url = os.environ.get("GCAL_ICS_URL", "").strip()
    if not url:
        return [], []
    try:
        import icalendar, recurring_ical_events
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        cal = icalendar.Calendar.from_ical(r.content)
        start = dt.datetime.combine(today, dt.time.min, TZ)
        end = start + dt.timedelta(days=1)
        allday, timed = [], []
        for ev in recurring_ical_events.of(cal).between(start, end):
            title = str(ev.get("SUMMARY", "Untitled"))
            where = str(ev.get("LOCATION", "") or "")
            s = ev.get("DTSTART").dt
            e = ev.get("DTEND").dt if ev.get("DTEND") else None
            if isinstance(s, dt.datetime):
                s = s.astimezone(TZ)
                e = e.astimezone(TZ) if isinstance(e, dt.datetime) else s
                timed.append((s, e, title, where))
            else:
                allday.append(title)
        timed.sort(key=lambda x: x[0])
        return allday, timed
    except Exception as e:
        print("calendar failed:", e, file=sys.stderr)
        return [], []


def get_tasks(query):
    token = os.environ.get("TODOIST_TOKEN", "").strip()
    if not token:
        return []
    out, cursor = [], None
    try:
        while True:
            params = {"query": query, "limit": 50}
            if cursor:
                params["cursor"] = cursor
            r = requests.get(
                "https://api.todoist.com/api/v1/tasks/filter",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=20,
            )
            r.raise_for_status()
            j = r.json()
            out += j.get("results", [])
            cursor = j.get("next_cursor")
            if not cursor:
                break
    except Exception as e:
        print("todoist failed:", e, file=sys.stderr)
    tasks = []
    for t in out:
        due = t.get("due") or {}
        date_str = due.get("date", "")
        when, overdue = "", False
        if "T" in date_str:
            d = dt.datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=TZ)
            d = d.astimezone(TZ)
            when = d.strftime("%-I:%M %p")
            overdue = d.date() < today
            sort_key = d.timestamp()
        else:
            try:
                dd = dt.date.fromisoformat(date_str[:10])
                overdue = dd < today
                sort_key = dt.datetime.combine(dd, dt.time(23, 59), TZ).timestamp()
            except ValueError:
                sort_key = 9e18
        if overdue:
            when = "Overdue"
        tasks.append((sort_key, t.get("content", ""), when))
    tasks.sort()
    return [(c, w) for _, c, w in tasks]


# ------------------------------------------------------------------ drawing
img = Image.new("L", (W, H), 255)
d = ImageDraw.Draw(img)
_font_cache = {}

def f(size, weight=400):
    key = (size, weight)
    if key not in _font_cache:
        ft = ImageFont.truetype(FONT_PATH, size * S)
        try:
            ft.set_variation_by_axes([min(max(size, 9), 40), weight])
        except Exception:
            pass
        _font_cache[key] = ft
    return _font_cache[key]

def text(xy, s, font, fill=BLACK, anchor="la", spacing=0):
    if spacing:
        x, y = xy
        for ch in s:
            d.text((x, y), ch, font=font, fill=fill, anchor=anchor)
            x += d.textlength(ch, font=font) + spacing * S
        return
    d.text(xy, s, font=font, fill=fill, anchor=anchor)

def label(y, s):
    text((M, y), s.upper(), f(11, 700), MID, spacing=2.2)

def clean(s):
    s = re.sub(r"[^\w\s,.'&:()/@#+!?$%-]", "", s)
    return re.sub(r"\s+", " ", s).strip()

def fit(s, font, max_w):
    s = clean(s)
    if d.textlength(s, font=font) <= max_w:
        return s
    while s and d.textlength(s + "…", font=font) > max_w:
        s = s[:-1]
    return s.rstrip() + "…"

def star(cx, cy, R, fill=BLACK):
    pts = []
    for i in range(10):
        rr = R if i % 2 == 0 else R * 0.45
        a = math.radians(-90 + i * 36)
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, fill=fill)

def tree(x, y, h):
    w = h * 0.8
    for top, bot in [(0.18, 0.45), (0.38, 0.72), (0.58, 1.0)]:
        ty, by = y + h * top, y + h * bot * 0.82
        half = w / 2 * bot
        d.line((x, ty, x - half, by), fill=BLACK, width=2 * S)
        d.line((x, ty, x + half, by), fill=BLACK, width=2 * S)
        d.line((x - half, by, x + half, by), fill=BLACK, width=2 * S)
    d.line((x, y + h * 0.82, x, y + h), fill=BLACK, width=3 * S)
    star(x, y + h * 0.12, 4 * S)

def icon(kind, cx, cy):
    lw = 3 * S
    def sun(x, y, r):
        d.ellipse((x - r, y - r, x + r, y + r), outline=BLACK, width=lw)
        for a in range(0, 360, 45):
            c, s_ = math.cos(math.radians(a)), math.sin(math.radians(a))
            d.line((x + c * (r + 7 * S), y + s_ * (r + 7 * S), x + c * (r + 14 * S), y + s_ * (r + 14 * S)), fill=BLACK, width=lw)
    def cloud(x, y, sc=1.0, fill=255):
        r1, r2, r3 = 11 * S * sc, 16 * S * sc, 10 * S * sc
        parts = [(x - 14 * S * sc, y + 3 * S * sc, r1), (x + 2 * S * sc, y - 4 * S * sc, r2), (x + 18 * S * sc, y + 4 * S * sc, r3)]
        for px, py, r in parts:
            d.ellipse((px - r, py - r, px + r, py + r), fill=BLACK)
        base = (x - 25 * S * sc, y + 3 * S * sc, x + 28 * S * sc, y + 14 * S * sc)
        d.rounded_rectangle(base, radius=6 * S * sc, fill=BLACK)
        inset = lw
        for px, py, r in parts:
            d.ellipse((px - r + inset, py - r + inset, px + r - inset, py + r - inset), fill=fill)
        d.rounded_rectangle((base[0] + inset, base[1] + inset - 4 * S, base[2] - inset, base[3] - inset), radius=5 * S * sc, fill=fill)
    if kind == "sun":
        sun(cx, cy, 15 * S)
    elif kind == "partly":
        sun(cx - 8 * S, cy - 8 * S, 11 * S)
        cloud(cx + 6 * S, cy + 8 * S, 0.9)
    elif kind == "cloud":
        cloud(cx, cy)
    elif kind == "fog":
        cloud(cx, cy - 6 * S, 0.9)
        for i in range(3):
            d.line((cx - 24 * S, cy + (16 + i * 7) * S, cx + 24 * S, cy + (16 + i * 7) * S), fill=BLACK, width=2 * S)
    elif kind in ("rain", "storm", "snow"):
        cloud(cx, cy - 8 * S)
        for i, dx in enumerate((-14, 0, 14)):
            x = cx + dx * S
            if kind == "snow":
                d.ellipse((x - 3 * S, cy + 18 * S, x + 3 * S, cy + 24 * S), fill=BLACK)
            else:
                d.line((x + 3 * S, cy + 14 * S, x - 3 * S, cy + 26 * S), fill=BLACK, width=lw)
        if kind == "storm":
            d.polygon([(cx + 2 * S, cy + 10 * S), (cx - 6 * S, cy + 24 * S), (cx, cy + 24 * S), (cx - 4 * S, cy + 34 * S), (cx + 8 * S, cy + 19 * S), (cx + 2 * S, cy + 19 * S)], fill=BLACK)


def thanksgiving(year):
    nov1 = dt.date(year, 11, 1)
    first_thu = nov1 + dt.timedelta(days=(3 - nov1.weekday()) % 7)
    return first_thu + dt.timedelta(weeks=3)


# ------------------------------------------------------------------ build
weather = get_weather()
allday, timed = get_events()
today_tasks = get_tasks("today | overdue")
tomorrow_tasks = get_tasks("tomorrow")

# header
y = 40 * S
text((M, y), today.strftime("%A").upper(), f(13, 700), MID, spacing=3)
text((M - 3 * S, y + 18 * S), today.strftime("%b ") + str(today.day), f(84, 700), BLACK)

rx = W - M
if weather:
    cond, kind = weather_text(weather["code"])
    text((rx, y + 22 * S), f"{weather['temp']}°", f(64, 300), BLACK, anchor="ra")
    temp_w = d.textlength(f"{weather['temp']}°", font=f(64, 300))
    icon(kind, rx - temp_w - 42 * S, y + 58 * S)
    text((rx, y + 98 * S), cond, f(14, 500), DARK, anchor="ra")
    text((rx, y + 118 * S), f"H {weather['hi']}°   L {weather['lo']}°   {weather['rain']}% rain", f(13, 400), MID, anchor="ra")
else:
    text((rx, y + 60 * S), "Weather unavailable", f(13, 400), MID, anchor="ra")

# year progress
y = 200 * S
year_len = 366 if (today.year % 4 == 0 and (today.year % 100 or today.year % 400 == 0)) else 365
doy = today.timetuple().tm_yday
pct = doy / year_len
label(y, f"Day {doy} of {year_len}")
text((W - M, y - 2 * S), f"{pct*100:.1f}%", f(13, 700), BLACK, anchor="ra")
bar_y = y + 24 * S
d.rounded_rectangle((M, bar_y, W - M, bar_y + 10 * S), radius=5 * S, outline=BLACK, width=2 * S)
d.rounded_rectangle((M, bar_y, M + max((W - 2 * M) * pct, 10 * S), bar_y + 10 * S), radius=5 * S, fill=BLACK)
for i in range(1, 12):
    x = M + (W - 2 * M) * (i / 12)
    d.line((x, bar_y + 14 * S, x, bar_y + 18 * S), fill=LIGHT, width=1 * S)
days_left = year_len - doy
text((W - M, bar_y + 24 * S), f"{days_left} day{'s' if days_left != 1 else ''} left in {today.year}", f(11, 400), MID, anchor="ra")

# Christmas season only: day after Thanksgiving through Dec 25
xmas = dt.date(today.year, 12, 25)
if thanksgiving(today.year) < today <= xmas:
    n = (xmas - today).days
    msg = "Merry Christmas" if n == 0 else f"{n} day{'s' if n != 1 else ''} to Christmas"
    tree(M + 9 * S, bar_y + 20 * S, 26 * S)
    text((M + 26 * S, bar_y + 24 * S), msg, f(11, 500), DARK)

# agenda
y = 290 * S
label(y, "Agenda")
y += 26 * S
AGENDA_BOTTOM = 476 * S
for a in allday[:2]:
    chip_w = d.textlength("ALL DAY", font=f(10, 700)) + 20 * S
    d.rounded_rectangle((M, y, M + chip_w, y + 22 * S), radius=11 * S, outline=BLACK, width=2 * S)
    text((M + 10 * S, y + 11 * S), "ALL DAY", f(10, 700), BLACK, anchor="lm")
    text((M + 86 * S, y + 11 * S), fit(a, f(17, 500), W - M - (M + 86 * S)), f(17, 500), DARK, anchor="lm")
    y += 38 * S

upcoming = [e for e in timed if e[1] > now]
done = [e for e in timed if e[1] <= now]
if not timed and not allday:
    text((M, y), "Nothing on the calendar.", f(17, 400), MID)
elif not upcoming and timed:
    text((M, y), "That's everything on the calendar today.", f(15, 400), MID)
next_marked = False
for s, e, title, where in upcoming:
    if y + (56 if not next_marked else 44) * S > AGENDA_BOTTOM:
        more = len(upcoming) - upcoming.index((s, e, title, where))
        text((M + 20 * S, y), f"+ {more} more", f(13, 500), MID)
        break
    is_next = not next_marked
    next_marked = True
    big = is_next
    tsize = 30 if big else 22
    start_txt = s.strftime("%-I:%M")
    d.line((M + 4 * S, y + 4 * S, M + 4 * S, y + (56 if big else 44) * S), fill=BLACK if big else LIGHT, width=4 * S)
    text((M + 20 * S, y), start_txt, f(tsize, 700), BLACK)
    sw = d.textlength(start_txt, font=f(tsize, 700))
    text((M + 24 * S + sw, y + (13 if big else 8) * S), s.strftime("%p"), f(12, 700), MID)
    text((M + 20 * S, y + (38 if big else 28) * S), f"until {e.strftime('%-I:%M %p')}", f(12, 400), MID)
    tx = M + 150 * S
    pill_w = (d.textlength("NEXT UP", font=f(10, 700)) + 18 * S) if is_next else 0
    title_max = W - M - tx - (pill_w + 10 * S if is_next else 0)
    text((tx, y + 2 * S), fit(title, f(20 if big else 17, 700 if big else 600), title_max), f(20 if big else 17, 700 if big else 600), BLACK)
    if where:
        text((tx, y + (30 if big else 26) * S), fit(where, f(14, 400), W - M - tx), f(14, 400), MID)
    if is_next:
        d.rounded_rectangle((W - M - pill_w, y + 2 * S, W - M, y + 22 * S), radius=10 * S, fill=BLACK)
        text((W - M - pill_w / 2, y + 12 * S), "NEXT UP", f(10, 700), 255, anchor="mm")
    y += (74 if big else 58) * S

# tasks (start right below the agenda so short days leave room for more tasks)
y = max(y + 28 * S, 420 * S)
y = min(y, 510 * S)
d.line((M, y - 22 * S, W - M, y - 22 * S), fill=RULE, width=1 * S)
n = len(today_tasks)
label(y, f"Today  ·  {n} task{'s' if n != 1 else ''}" if n else "Today")
y += 30 * S
TASKS_BOTTOM = 728 * S
max_today = 5
if not today_tasks:
    text((M, y), "Nothing due today.", f(15, 400), MID)
    y += 30 * S
for i, (t, when) in enumerate(today_tasks[:max_today]):
    d.ellipse((M, y + 2 * S, M + 18 * S, y + 20 * S), outline=BLACK, width=2 * S)
    when_w = d.textlength(when, font=f(13, 600 if when == "Overdue" else 400)) if when else 0
    text((M + 32 * S, y), fit(t, f(17, 500), W - 2 * M - 32 * S - when_w - 16 * S), f(17, 500), BLACK)
    if when:
        text((W - M, y + 2 * S), when, f(13, 600 if when == "Overdue" else 400), BLACK if when == "Overdue" else MID, anchor="ra")
    y += 32 * S
if len(today_tasks) > max_today:
    text((M + 32 * S, y), f"+ {len(today_tasks) - max_today} more", f(13, 500), MID)
    y += 26 * S

y += 12 * S
label(y, "Tomorrow")
y += 30 * S
if not tomorrow_tasks:
    text((M, y), "Nothing due. Clean slate.", f(15, 400), MID)
else:
    room = max(1, int((TASKS_BOTTOM - y) // (28 * S)))
    if len(tomorrow_tasks) <= room:
        show, extra = tomorrow_tasks, 0
    elif room >= 2:
        show = tomorrow_tasks[:room - 1]
        extra = len(tomorrow_tasks) - len(show)
    else:
        show, extra = tomorrow_tasks[:1], len(tomorrow_tasks) - 1
    for i, (t, when) in enumerate(show):
        inline_more = extra and room == 1
        right = f"+ {extra} more" if inline_more else (when if when and when != "Overdue" else "")
        right_w = d.textlength(right, font=f(12, 400)) if right else 0
        d.ellipse((M, y + 3 * S, M + 14 * S, y + 17 * S), outline=MID, width=2 * S)
        text((M + 32 * S, y), fit(t, f(15, 400), W - 2 * M - 32 * S - right_w - 16 * S), f(15, 400), MID)
        if right:
            text((W - M, y + 2 * S), right, f(12, 400), MID, anchor="ra")
        y += 28 * S
    if extra and room >= 2:
        text((M + 32 * S, y), f"+ {extra} more", f(13, 500), MID)

# footer
fy = H - 40 * S
d.line((M, fy - 18 * S, W - M, fy - 18 * S), fill=RULE, width=1 * S)
text((M, fy), PLACE, f(11, 500), MID)
text((W - M, fy), "Updated " + now.strftime("%-I:%M %p"), f(11, 500), MID, anchor="ra")

# save: shrink to the Kindle's real size and its 16 gray levels
os.makedirs(OUT_DIR, exist_ok=True)
small = img.resize((600, 800), Image.LANCZOS).point(lambda v: round(v / 17) * 17)
small.save(os.path.join(OUT_DIR, OUT_NAME))
with open(os.path.join(OUT_DIR, "index.html"), "w") as fh:
    fh.write("<!doctype html><title>.</title>")
print("saved", os.path.join(OUT_DIR, OUT_NAME))
