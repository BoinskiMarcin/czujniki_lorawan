"""Pulpit Dash: szeregi czasowe, stan węzłów, łącze radiowe."""
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Dash, Input, Output, dash_table, dcc, html
from sqlalchemy import text

REF = {"temperature": "temperature", "air_temperature": "temperature",
       "humidity": "humidity"}  # pomiar czujnika -> kolumna IMGW
RANGES = [{"label": "24 h", "value": "24"}, {"label": "7 dni", "value": "168"},
          {"label": "Całość", "value": "all"}]


def init(server, engine):
    app = Dash(__name__, server=server, url_base_pathname="/")

    def q(sql, **params):
        df = pd.read_sql(text(sql), engine, params=params)
        for c in ("received_at", "measured_at"):
            if c in df:
                df[c] = pd.to_datetime(df[c], utc=True, format="ISO8601")
        return df

    def trim(df, col, rng):
        if rng == "all":
            return df
        return df[df[col] >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=int(rng))]

    def nodes_table():
        u = q("SELECT device_id, session_id, f_cnt, received_at, battery FROM uplinks")
        now, rows = pd.Timestamp.now(tz="UTC"), []
        for dev, g in u.groupby("device_id"):
            day = g[g.received_at >= now - pd.Timedelta(hours=24)]
            expected = day.groupby("session_id").f_cnt.agg(lambda s: s.max() - s.min() + 1).sum()
            bat = g.sort_values("received_at").battery.dropna()
            rows.append({"urządzenie": dev,
                         "ostatni uplink (UTC)": g.received_at.max().strftime("%Y-%m-%d %H:%M"),
                         "minut temu": int((now - g.received_at.max()).total_seconds() // 60),
                         "PDR 24 h [%]": round(100 * len(day) / expected, 1) if expected else None,
                         "ramek 24 h": len(day),
                         "bateria [%]": round(bat.iloc[-1], 1) if len(bat) else None})
        return dash_table.DataTable(rows, style_cell={"textAlign": "left", "padding": "4px 10px"})

    def layout():
        devices = q("SELECT DISTINCT device_id FROM uplinks ORDER BY 1").device_id.tolist()
        stations = q("SELECT DISTINCT station_id FROM imgw ORDER BY 1").station_id.tolist()
        return html.Div(style={"maxWidth": "1100px", "margin": "auto", "fontFamily": "sans-serif"}, children=[
            html.H2("Sieć LoRaWAN: pulpit"),
            html.Div(style={"display": "flex", "gap": "12px"}, children=[
                dcc.Dropdown(devices, devices[0] if devices else None, id="device", clearable=False, style={"width": 240}),
                dcc.Dropdown(id="metric", clearable=False, style={"width": 200}),
                dcc.Dropdown(stations, stations[0] if stations else None, id="station", placeholder="Stacja IMGW", style={"width": 200}),
                dcc.RadioItems(RANGES, "168", id="range", inline=True)]),
            html.H3("Pomiar czujnika i dane IMGW"), dcc.Graph(id="ts"),
            html.H3("Stan węzłów"), nodes_table(),
            html.H3("Łącze radiowe (według bramki)"), dcc.Graph(id="rssi"), dcc.Graph(id="snr")])

    app.layout = layout

    @app.callback(Output("metric", "options"), Output("metric", "value"), Input("device", "value"))
    def metrics(device):
        names = q("SELECT DISTINCT name FROM measurements WHERE device_id=:d ORDER BY 1", d=device).name.tolist()
        default = next((n for n in ("temperature", "air_temperature", "battery") if n in names), None)
        return names, default or (names[0] if names else None)

    @app.callback(Output("ts", "figure"), Input("device", "value"), Input("metric", "value"),
                  Input("station", "value"), Input("range", "value"))
    def series(device, metric, station, rng):
        fig = go.Figure()
        df = trim(q("SELECT received_at, value FROM measurements WHERE device_id=:d AND name=:n ORDER BY 1",
                    d=device, n=metric), "received_at", rng)
        fig.add_scatter(x=df.received_at, y=df.value, mode="lines", name=f"{device}: {metric}")
        if metric in REF and station:
            ref = trim(q("SELECT measured_at, temperature, humidity FROM imgw WHERE station_id=:s ORDER BY 1",
                         s=station), "measured_at", rng)
            fig.add_scatter(x=ref.measured_at, y=ref[REF[metric]], mode="lines+markers",
                            name=f"IMGW {station}: {REF[metric]}")
        return fig.update_layout(margin=dict(t=20), hovermode="x unified")

    @app.callback(Output("rssi", "figure"), Output("snr", "figure"),
                  Input("device", "value"), Input("range", "value"))
    def radio(device, rng):
        df = trim(q("""SELECT received_at, gateway_id, rssi, snr FROM rx
                       JOIN uplinks USING (device_id, session_id, f_cnt)
                       WHERE device_id=:d ORDER BY 1""", d=device), "received_at", rng)
        return [px.scatter(df, x="received_at", y=c, color="gateway_id", title=t)
                for c, t in (("rssi", "RSSI [dBm]"), ("snr", "SNR [dB]"))]
