"""Kolektor: webhook TTN + IMGW + uzupełnianie braków ze Storage Integration."""
import hmac
import json
import logging
import os
from datetime import datetime, timezone

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, abort, request
from sqlalchemy import create_engine, text

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("kolektor")

DB_URL = os.getenv("DATABASE_URL", "sqlite:///lora.db")
DB_URL = DB_URL.replace("postgresql://", "postgresql+psycopg://", 1)
TOKEN = os.environ["WEBHOOK_TOKEN"]
STATION = os.getenv("IMGW_STATION_ID", "12250")  # 12250 = Toruń
APP_ID = os.getenv("TTN_APP_ID")
API_KEY = os.getenv("TTN_API_KEY")

engine = create_engine(DB_URL, pool_pre_ping=True)

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS uplinks (
        device_id TEXT, session_id TEXT, f_cnt BIGINT, received_at TIMESTAMPTZ,
        sf INTEGER, battery REAL, decoded TEXT, raw TEXT,
        PRIMARY KEY (device_id, session_id, f_cnt))""",
    """CREATE TABLE IF NOT EXISTS rx (
        device_id TEXT, session_id TEXT, f_cnt BIGINT, gateway_id TEXT,
        rssi REAL, snr REAL,
        PRIMARY KEY (device_id, session_id, f_cnt, gateway_id))""",
    """CREATE TABLE IF NOT EXISTS imgw (
        station_id TEXT, measured_at TIMESTAMPTZ, temperature REAL,
        humidity REAL, pressure REAL, wind REAL, rain REAL,
        PRIMARY KEY (station_id, measured_at))""",
]
with engine.begin() as con:
    for statement in SCHEMA:
        con.execute(text(statement))
    if engine.dialect.name == "postgresql":
        # Blokuje dostęp do tabel przez publiczne API Supabase.
        for table in ("uplinks", "rx", "imgw"):
            con.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def save_uplink(msg):
    up = msg.get("uplink_message")
    if not up:
        return
    decoded = up.get("decoded_payload") or {}
    battery = next((number(decoded[k]) for k in
                    ("battery", "BatV", "battery_voltage", "vbat") if k in decoded), None)
    key = {
        "device_id": msg["end_device_ids"]["device_id"],
        "session_id": up.get("session_key_id", ""),
        "f_cnt": up.get("f_cnt", 0),  # TTN pomija pole równe 0
    }
    lora = up.get("settings", {}).get("data_rate", {}).get("lora", {})
    with engine.begin() as con:
        con.execute(text("""INSERT INTO uplinks VALUES (:device_id, :session_id,
            :f_cnt, :received_at, :sf, :battery, :decoded, :raw)
            ON CONFLICT DO NOTHING"""),
            {**key, "received_at": msg.get("received_at") or up.get("received_at"),
             "sf": lora.get("spreading_factor"), "battery": battery,
             "decoded": json.dumps(decoded), "raw": json.dumps(msg)})
        for r in up.get("rx_metadata", []):
            con.execute(text("""INSERT INTO rx VALUES (:device_id, :session_id,
                :f_cnt, :gateway_id, :rssi, :snr) ON CONFLICT DO NOTHING"""),
                {**key, "gateway_id": r.get("gateway_ids", {}).get("gateway_id", "?"),
                 "rssi": r.get("rssi"), "snr": r.get("snr", 0)})


def fetch_imgw():
    resp = requests.get(
        f"https://danepubliczne.imgw.pl/api/data/synop/id/{STATION}", timeout=30)
    resp.raise_for_status()
    d = resp.json()
    measured = f"{d['data_pomiaru']}T{int(d['godzina_pomiaru']):02d}:00:00+00:00"
    with engine.begin() as con:
        con.execute(text("""INSERT INTO imgw VALUES (:s, :t, :temp, :hum, :pres,
            :wind, :rain) ON CONFLICT DO NOTHING"""),
            {"s": STATION, "t": measured, "temp": number(d.get("temperatura")),
             "hum": number(d.get("wilgotnosc_wzgledna")),
             "pres": number(d.get("cisnienie")),
             "wind": number(d.get("predkosc_wiatru")),
             "rain": number(d.get("suma_opadu"))})
    log.info("IMGW: %s", measured)


def backfill():
    if not (APP_ID and API_KEY):
        return
    resp = requests.get(
        f"https://eu1.cloud.thethings.network/api/v3/as/applications/{APP_ID}"
        "/packages/storage/uplink_message",
        params={"last": "24h"},
        headers={"Authorization": f"Bearer {API_KEY}",
                 "Accept": "text/event-stream"},
        timeout=60)
    resp.raise_for_status()
    count = 0
    for line in resp.text.splitlines():
        line = line.removeprefix("data:").strip()
        if line.startswith("{"):
            item = json.loads(line)
            save_uplink(item.get("result", item))
            count += 1
    log.info("Storage Integration: przetworzono %s ramek", count)


app = Flask(__name__)


@app.post("/ttn")
def ttn():
    if not hmac.compare_digest(request.headers.get("X-Token", "").encode(),
                               TOKEN.encode()):
        abort(401)
    save_uplink(request.get_json())
    return "", 204


@app.get("/health")
def health():
    with engine.connect() as con:
        n, last = con.execute(text(
            "SELECT COUNT(*), MAX(received_at) FROM uplinks")).one()
        weather = con.execute(text("SELECT COUNT(*) FROM imgw")).scalar()
    return {"uplinks": n, "last_uplink": str(last), "imgw_rows": weather}


scheduler = BackgroundScheduler(timezone="UTC")
now = datetime.now(timezone.utc)
scheduler.add_job(fetch_imgw, "interval", minutes=20, next_run_time=now)
scheduler.add_job(backfill, "interval", hours=6, next_run_time=now)
scheduler.start()
