"""Publish recent changes in Codex weekly quota to the local PhoneBox agent."""
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import time

MOSCOW = dt.timezone(dt.timedelta(hours=3))
CACHE = Path(__file__).with_suffix('.v2.json')
ROOT = Path.home() / '.codex' / 'sessions'


def collect(now, cutoff):
    try:
        cache = json.loads(CACHE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        cache = {}
    files = {}
    samples = []
    buckets = [0] * 24
    for path in ROOT.rglob('*.jsonl'):
        try:
            stat = path.stat()
            if stat.st_mtime < cutoff:
                continue
            key = str(path.relative_to(ROOT))
            offset, rows, previous, tokens = cache.get(key, [0, [], None, []])
            if offset > stat.st_size:
                offset, rows, previous, tokens = 0, [], None, []
            tokens = [row for row in tokens if row[0] > now - 21600]
            rows = [row for row in rows if row[0] >= cutoff]
            if offset < stat.st_size:
                with path.open('rb') as stream:
                    stream.seek(offset)
                    for line in stream:
                        if not line.endswith(b'\n'):
                            break
                        offset += len(line)
                        if b'"type":"token_count"' not in line[:240]:
                            continue
                        try:
                            event = json.loads(line)
                            stamp = dt.datetime.fromisoformat(event['timestamp']).timestamp()
                            payload = event['payload']
                            info = payload.get('info') or {}
                            total = (info.get('total_token_usage') or {}).get('total_tokens')
                            if total is not None:
                                last = (info.get('last_token_usage') or {}).get('total_tokens', 0)
                                delta = last if previous is None or total < previous else total - previous
                                previous = total
                                if delta > 0 and now - 21600 < stamp <= now:
                                    tokens.append([stamp, delta])
                            limits = payload.get('rate_limits')
                            if not limits or limits.get('limit_id') not in ('codex', None):
                                continue
                            if not cutoff <= stamp <= now:
                                continue
                            for slot in ('primary', 'secondary'):
                                quota = limits.get(slot)
                                if quota and quota['window_minutes'] == 10080:
                                    reset = int(quota['resets_at'])
                                    if stamp < reset <= stamp + 604860:
                                        rows.append([stamp, reset, float(quota['used_percent'])])
                        except (KeyError, TypeError, ValueError):
                            continue
            files[key] = [offset, rows, previous, tokens]
            for stamp, count in tokens:
                index = 23 - int((now - stamp) // 900)
                if 0 <= index < 24:
                    buckets[index] += count
            samples.extend(rows)
        except FileNotFoundError:
            continue
    temp = CACHE.with_suffix('.tmp')
    temp.write_text(json.dumps(files, separators=(',', ':')))
    os.replace(temp, CACHE)
    return sorted(samples), buckets


def usage(samples, start, end=None):
    baseline = next((row for row in reversed(samples) if row[0] <= start), None)
    if not baseline:
        return '—'
    _, reset, previous = baseline
    total = 0
    for stamp, new_reset, percent in samples:
        if end is not None and stamp > end:
            break
        if stamp <= start:
            continue
        if stamp >= reset:
            previous = 0
        elif abs(new_reset - reset) > 60:
            return '—'
        total += max(0, percent - previous)
        previous = max(previous, percent)
        reset = new_reset
    return f'{total:g}%'


def work_hours(start, end):
    day = dt.datetime.fromtimestamp(start, MOSCOW).replace(
        hour=0, minute=0, second=0, microsecond=0)
    seconds = 0
    while day.timestamp() < end:
        if day.weekday() < 5:
            for first, last in ((8, 12), (13, 17), (19, 21)):
                left = max(start, day.replace(hour=first).timestamp())
                right = min(end, day.replace(hour=last).timestamp())
                seconds += max(0, right - left)
        day += dt.timedelta(days=1)
    return seconds / 3600


def forecast(samples, now, midnight):
    if not samples:
        return None
    _, reset, used = samples[-1]
    if reset <= now:
        return None
    remaining = max(0, 100 - used)
    hours = work_hours(now, reset)
    today = work_hours(now, min(midnight + 86400, reset))
    opening = next((row for row in reversed(samples) if row[0] <= midnight), None)
    start = midnight
    if opening and opening[1] <= now:
        start = opening[1]
        opening_limit = 100
    elif opening and abs(opening[1] - reset) <= 60:
        opening_limit = 100 - opening[2]
    else:
        opening_limit = None
    elapsed = work_hours(start, now)
    spent = max(0, opening_limit - remaining) if opening_limit is not None else None
    quarters = hours * 4
    rate = spent / (elapsed * 4) if elapsed >= 0.25 and spent is not None else None
    budget = remaining / quarters if quarters else 0
    allocation = budget * today * 4
    over = None
    if spent is not None and today + elapsed > 0:
        planned = opening_limit / (hours + elapsed)
        allocation = planned * (elapsed + today)
        over = max(0, spent - planned * elapsed)
        if today > 0:
            budget = max(0, allocation - spent) / (today * 4)
    reset_time = dt.datetime.fromtimestamp(reset, MOSCOW)
    weekday = ('ПН', 'ВТ', 'СР', 'ЧТ', 'ПТ', 'СБ', 'ВС')[reset_time.weekday()]
    return {
        'reset': f'{weekday} {reset_time:%H:%M}',
        'left': remaining, 'quarters': quarters, 'quarter': budget,
        'day': allocation, 'today': budget * today * 4, 'over': over,
        'quarterRate': rate, 'enough': rate * quarters <= remaining if rate is not None else None
    }


def main():
    now = time.time()
    midnight = dt.datetime.fromtimestamp(now, MOSCOW).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    samples, buckets = collect(now, now - 48 * 3600)
    hour = usage(samples, now - 3600)
    day = usage(samples, midnight)
    data = {'value': f'{hour}  /  {day}', 'sub': '60 мин  /  сегодня · МСК'}
    data['quarters'] = [
        usage(samples, now - (i + 1) * 900, now - i * 900)
        for i in reversed(range(24))
    ]
    data['minute'] = dt.datetime.fromtimestamp(now, MOSCOW).strftime('%H:%M')
    data['plan'] = forecast(samples, now, midnight)
    data['quarterUsage'] = usage(samples, now - 900)
    data['tokens'] = buckets
    conn = http.client.HTTPConnection('127.0.0.1', 8765, timeout=5)
    try:
        conn.request('POST', '/api/push/codex-usage?ttl=240', json.dumps(data),
                     {'Content-Type': 'application/json'})
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f'PhoneBox HTTP {response.status}')
        print(hour, day, len(samples))
    finally:
        conn.close()


if __name__ == '__main__':
    main()
