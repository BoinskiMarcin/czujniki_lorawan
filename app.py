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
STATIONS = [x.strip() for x in os.getenv("IMGW_STATION_ID", "12250").split(",")]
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
    """CREATE TABLE IF NOT EXISTS measurements (
        device_id TEXT, received_at TIMESTAMPTZ, name TEXT, value DOUBLE PRECISION,
        PRIMARY KEY (device_id, received_at, name))""",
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
        for table in ("uplinks", "rx", "imgw", "measurements"):
            con.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract(up):
    """Zwraca (bateria %, {nazwa: wartość}) z decoded_payload."""
    dec = up.get("decoded_payload") or {}
    m = {k: float(v) for k, v in dec.items()
         if isinstance(v, (int, float)) and not isinstance(v, bool)}
    for block in dec.get("messages") or []:  # format SenseCAP
        for item in block if isinstance(block, list) else [block]:
            v = item.get("measurementValue") if isinstance(item, dict) else None
            if isinstance(v, (int, float)):
                m[item["type"].lower().replace(" ", "_")] = float(v)
    last = number((up.get("last_battery_percentage") or {}).get("value"))
    return m.get("battery", last), m


def _save(con, msg):
    up = msg.get("uplink_message")
    if not up:
        return
    battery, meas = extract(up)
    key = {"device_id": msg["end_device_ids"]["device_id"],
           "session_id": up.get("session_key_id", ""),
           "f_cnt": up.get("f_cnt", 0)}  # TTN pomija pole równe 0
    when = msg.get("received_at") or up.get("received_at")
    lora = up.get("settings", {}).get("data_rate", {}).get("lora", {})
    con.execute(text("""INSERT INTO uplinks (device_id, session_id, f_cnt,
        received_at, sf, battery, decoded, raw) VALUES (:device_id, :session_id,
        :f_cnt, :t, :sf, :battery, :decoded, :raw)
        ON CONFLICT (device_id, session_id, f_cnt)
        DO UPDATE SET battery = EXCLUDED.battery"""),
        {**key, "t": when, "sf": lora.get("spreading_factor"), "battery": battery,
         "decoded": json.dumps(up.get("decoded_payload") or {}),
         "raw": json.dumps(msg)})
    for r in up.get("rx_metadata", []):
        con.execute(text("""INSERT INTO rx VALUES (:device_id, :session_id, :f_cnt,
            :gw, :rssi, :snr) ON CONFLICT DO NOTHING"""),
            {**key, "gw": r.get("gateway_ids", {}).get("gateway_id", "?"),
             "rssi": r.get("rssi"), "snr": r.get("snr", 0)})
    for name, value in meas.items():
        con.execute(text("""INSERT INTO measurements VALUES (:d, :t, :n, :v)
            ON CONFLICT DO NOTHING"""),
            {"d": key["device_id"], "t": when, "n": name, "v": value})


def save_uplink(msg):
    with engine.begin() as con:
        _save(con, msg)


def rebuild():
    """Jednorazowo uzupełnia measurements i baterię ze starych ramek (z raw)."""
    with engine.begin() as con:
        need = con.execute(text("""SELECT (SELECT MIN(received_at) FROM uplinks) <
            COALESCE((SELECT MIN(received_at) FROM measurements), '9999-01-01')""")).scalar()
        if need:
            for raw in con.execute(text("SELECT raw FROM uplinks")).scalars().all():
                _save(con, json.loads(raw))
            log.info("Przebudowano measurements")


def fetch_imgw():
    for station in STATIONS:
        resp = requests.get(
            f"https://danepubliczne.imgw.pl/api/data/synop/id/{station}", timeout=30)
        resp.raise_for_status()
        d = resp.json()
        measured = f"{d['data_pomiaru']}T{int(d['godzina_pomiaru']):02d}:00:00+00:00"
        with engine.begin() as con:
            con.execute(text("""INSERT INTO imgw VALUES (:s, :t, :temp, :hum, :pres,
                :wind, :rain) ON CONFLICT DO NOTHING"""),
                {"s": station, "t": measured, "temp": number(d.get("temperatura")),
                 "hum": number(d.get("wilgotnosc_wzgledna")),
                 "pres": number(d.get("cisnienie")),
                 "wind": number(d.get("predkosc_wiatru")),
                 "rain": number(d.get("suma_opadu"))})
        log.info("IMGW %s: %s", station, measured)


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
scheduler.add_job(rebuild, next_run_time=now)
scheduler.add_job(backfill, "interval", hours=6, next_run_time=now)
scheduler.start()

from dashboard import init  # noqa: E402
init(app, engine)
