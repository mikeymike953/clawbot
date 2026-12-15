# clawbot

A Flask app on Render with two parts.

## Live California traffic

Pulls Caltrans PeMS 5-minute freeway sensor data (Districts 3 to 12) and serves:

- `/` a live map of freeway speeds, refreshed every minute, plus commute times and the slowest corridors
- `/api/traffic` the latest sensor snapshot as JSON (cached 60 seconds)
- `/api/commutes` estimated travel times for the commutes defined in `traffic.py`

Commute times add up distance divided by speed between neighboring sensors. Stretches with no usable sensors are
estimated at a fixed speed, and the response says how much of the time is estimated. To add a commute, add an entry to
`COMMUTES` in `traffic.py` with a freeway number, direction and start and end coordinates.

## Telegram bot

Set `TELEGRAM_BOT_TOKEN`. The webhook registers itself on Render. Send `ping`, or `traffic` / `commute` for current
commute times.

## Run locally

    pip install -r requirements.txt
    flask --app app run
