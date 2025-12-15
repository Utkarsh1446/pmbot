from datetime import datetime
try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

now = datetime.now(tz=ZoneInfo("America/New_York"))
print(f"Now (NY): {now}")

current_hour = now.replace(minute=0, second=0, microsecond=0)
print(f"Current Hour: {current_hour}")

month = current_hour.strftime("%B").lower()
day = current_hour.day
hour_int = int(current_hour.strftime("%I"))
am_pm = current_hour.strftime("%p").lower()

slug = f"bitcoin-up-or-down-{month}-{day}-{hour_int}{am_pm}-et"
print(f"Slug: {slug}")
