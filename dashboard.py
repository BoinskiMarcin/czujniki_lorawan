"""Pulpit Dash + Bootstrap: przegląd, szeregi czasowe, łącze radiowe; motyw jasny/ciemny."""
import dash_bootstrap_components as dbc
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, dcc, html
from plotly.subplots import make_subplots
from sqlalchemy import text

ANOM_DEVICE = "milesight-temp-4"
TRAIN_END = pd.Timestamp("2026-12-23", tz="Europe/Warsaw")        # próg wyznaczony z danych sprzed tej daty
EXCL = (pd.Timestamp("2026-12-17 10:00", tz="Europe/Warsaw"), pd.Timestamp("2026-12-17 16:00", tz="Europe/Warsaw"))
# wyniki z model_anomalie.py (test, 30 losowań anomalii wstrzykniętych; dane rzeczywiste: okres testowy)
MODELS = [("Isolation Forest", "0,65 ± 0,08", "0,71", "0,69", "0,90", "9,1% (1,6/dobę)", "22/22, −60 min"),
          ("Isolation Forest bez poziomów", "0,64 ± 0,08", "0,69", "0,57", "1,73", "8,5% (2,5/dobę)", "22/22, −60 min"),
          ("Mediana + MAD (ta zakładka)", "0,61 ± 0,16", "0,52", "0,90", "0,18", "3,7% (0,3/dobę)", "13/22, +40 min"),
          ("Próg stały (model naiwny)", "0,55 ± 0,10", "0,46", "0,86", "0,21", "3,9% (0,3/dobę)", "14/22, +50 min")]
HIDDEN = {"sensecap-tracker"}  # zbieramy, ale nie pokazujemy
TZ = "Europe/Warsaw"
METRICS = {"temperature": ("Temperatura", "°C"), "humidity": ("Wilgotność", "%"),
           "battery": ("Bateria", "%")}
RANGES = [("24 h", "24"), ("7 dni", "168"), ("Całość", "all")]
PALETTE = px.colors.qualitative.D3
GAP = pd.Timedelta(minutes=25)  # dłuższa przerwa = przerwa na wykresie


def btns(id, options, value, multi=False, wrap=False):
    cls = dbc.Checklist if multi else dbc.RadioItems
    return cls(id=id, options=[{"label": l, "value": v} for l, v in options], value=value,
               className="d-flex flex-wrap gap-1" if wrap else "btn-group",
               inputClassName="btn-check", labelClassName="btn btn-outline-primary btn-sm",
               labelCheckedClassName="active")


def init(server, engine):
    app = Dash(__name__, server=server, url_base_pathname="/", title="Sieć LoRaWAN",
               external_stylesheets=[dbc.themes.BOOTSTRAP])

    def q(sql, **params):
        df = pd.read_sql(text(sql), engine, params=params)
        for c in ("received_at", "measured_at"):
            if c in df:
                df[c] = pd.to_datetime(df[c], utc=True, format="ISO8601")
        return df

    def trim(df, rng):
        col = "received_at" if "received_at" in df else "measured_at"
        if rng == "all":
            return df
        return df[df[col] >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=int(rng))]

    def all_devices():
        d = q("SELECT DISTINCT device_id FROM uplinks ORDER BY 1").device_id
        return [x for x in d if x not in HIDDEN]

    def style(fig, theme, height):
        return fig.update_layout(
            template="plotly_dark" if theme == "dark" else "plotly_white",
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", height=height,
            margin=dict(t=40, r=10, l=10, b=10), hovermode="x unified",
            legend=dict(orientation="h", y=1.12))

    def card(title, value, sub=""):
        return dbc.Col(dbc.Card(dbc.CardBody([
            html.Div(title, className="text-body-secondary small"),
            html.Div(value, className="fs-2 fw-semibold"),
            html.Div(sub, className="text-body-secondary small")])), xs=6, md=3, className="mb-3")

    def badge(label, level):
        return dbc.Badge(label, color=level, pill=True, className="fs-6 fw-normal")

    # ---------- Przegląd ----------
    def overview():
        u = q("SELECT device_id, session_id, f_cnt, received_at, battery FROM uplinks")
        u = u[~u.device_id.isin(HIDDEN)]
        now, rows = pd.Timestamp.now(tz="UTC"), []
        for dev, g in u.groupby("device_id"):
            day = g[g.received_at >= now - pd.Timedelta(hours=24)]
            exp = day.groupby("session_id").f_cnt.agg(lambda s: s.max() - s.min() + 1).sum()
            bat = g.sort_values("received_at").battery.dropna()
            rows.append(dict(dev=dev, last=g.received_at.max(),
                             age=(now - g.received_at.max()).total_seconds() / 60,
                             pdr=100 * len(day) / exp if exp else None,
                             bat=bat.iloc[-1] if len(bat) else None))
        if not rows:
            return dbc.Alert("Brak danych.", color="secondary")
        pdrs = pd.Series([r["pdr"] for r in rows]).dropna()
        out = q("SELECT measured_at, temperature FROM imgw ORDER BY 1 DESC LIMIT 1")
        active = sum(r["age"] < 30 for r in rows)
        last = max(r["last"] for r in rows).tz_convert(TZ).strftime("%H:%M")
        cards = dbc.Row([
            card("Aktywne węzły", f"{active} / {len(rows)}", "ostatni uplink < 30 min"),
            card("Mediana PDR (24 h)", f"{pdrs.median():.1f} %" if len(pdrs) else "–"),
            card("Temperatura (IMGW)", f"{out.temperature[0]:.1f} °C" if len(out) else "–",
                 "stacja synoptyczna, kilkadziesiąt km stąd"),
            card("Ostatni uplink", last, "czas lokalny")])
        body = []
        for r in rows:
            age = r["age"]
            fresh = "success" if age < 15 else "warning" if age < 60 else "danger"
            age_txt = f"{age:.0f} min" if age < 60 else f"{age // 60:.0f} h {age % 60:.0f} min"
            pdr = r["pdr"]
            bat = r["bat"]
            body.append(html.Tr([
                html.Td(r["dev"], className="fw-semibold"),
                html.Td(r["last"].tz_convert(TZ).strftime("%d.%m %H:%M")),
                html.Td(badge(age_txt, fresh)),
                html.Td(badge("–" if pdr is None else f"{pdr:.1f} %", "secondary" if pdr is None
                              else "success" if pdr >= 99 else "warning" if pdr >= 95 else "danger")),
                html.Td(badge("–" if bat is None else f"{bat:.0f} %", "secondary" if bat is None
                              else "success" if bat >= 50 else "warning" if bat >= 20 else "danger"))]))
        head = html.Thead(html.Tr([html.Th(h) for h in
                                   ("Urządzenie", "Ostatni uplink", "Świeżość", "PDR 24 h", "Bateria")]))
        return [cards, dbc.Card(dbc.CardBody(dbc.Table([head, html.Tbody(body)], hover=True,
                                                       responsive=True, className="mb-0 align-middle")))]

    # ---------- Szeregi czasowe ----------
    def trace(d, name, color, hourly, metric):
        d = d.sort_values("received_at")
        if hourly:
            d = d.set_index("received_at").value.resample("1h").mean().reset_index()
        elif metric != "battery":
            gap = d[d.received_at.diff() > GAP].copy()
            gap["received_at"] -= pd.Timedelta(seconds=1)
            gap["value"] = float("nan")
            d = pd.concat([d, gap]).sort_values("received_at")
        return go.Scatter(x=d.received_at.dt.tz_convert(TZ), y=d.value, name=name, connectgaps=False,
                          mode="lines+markers" if metric == "battery" else "lines",
                          line=dict(color=color, width=1.8), legendgroup=name)

    def series(theme, rng, metric, mode, hourly, sel, colors):
        if not sel:
            return dbc.Alert("Wybierz co najmniej jeden czujnik.", color="info")
        label, unit = METRICS[metric]
        if metric == "battery":
            df = q("SELECT device_id, received_at, battery AS value FROM uplinks WHERE battery IS NOT NULL")
        else:
            df = q("SELECT device_id, received_at, value FROM measurements WHERE name=:n", n=metric)
        df = trim(df[df.device_id.isin(sel)], rng)
        if df.empty:
            return dbc.Alert("Brak danych w wybranym zakresie.", color="info")
        ref = None
        if metric != "battery":
            st = q("SELECT station_id FROM imgw LIMIT 1")
            if len(st):
                ref = trim(q(f"SELECT measured_at, {metric} AS value FROM imgw WHERE station_id=:s ORDER BY 1",
                             s=st.station_id[0]), rng)
                ref = ref.rename(columns={"measured_at": "received_at"})
                ref_name = f"IMGW {st.station_id[0]}"

        def add_ref(fig, **kw):
            if ref is not None and len(ref):
                fig.add_trace(go.Scatter(x=ref.received_at.dt.tz_convert(TZ), y=ref.value, name=ref_name,
                                         mode="lines+markers", marker=dict(size=4),
                                         line=dict(color="gray", dash="dash", width=1.5)), **kw)

        if mode == "together":
            fig = go.Figure()
            for dev in sel:
                fig.add_trace(trace(df[df.device_id == dev], dev, colors[dev], hourly, metric))
            add_ref(fig)
            fig.update_xaxes(rangeslider_visible=True)
            fig.update_yaxes(title_text=f"{label} [{unit}]")
            style(fig, theme, 560)
        else:
            fig = make_subplots(rows=len(sel), cols=1, shared_xaxes=True, subplot_titles=sel,
                                vertical_spacing=0.07)
            for i, dev in enumerate(sel, 1):
                fig.add_trace(trace(df[df.device_id == dev], dev, colors[dev], hourly, metric), row=i, col=1)
                add_ref(fig, row=i, col=1)
            for t in fig.data[1:]:
                if t.name and t.name.startswith("IMGW"):
                    t.showlegend = t is fig.data[[x.name for x in fig.data].index(t.name)]
            fig.update_yaxes(title_text=unit)
            style(fig, theme, max(320, 230 * len(sel)))
        return dbc.Card(dbc.CardBody(dcc.Graph(figure=fig, config={"displaylogo": False})))

    # ---------- Łącze radiowe ----------
    def radio(theme, rng, sel, colors):
        if not sel:
            return dbc.Alert("Wybierz co najmniej jeden czujnik.", color="info")
        df = q("""SELECT device_id, received_at, rssi, snr FROM rx
                  JOIN uplinks USING (device_id, session_id, f_cnt) ORDER BY 2""")
        df = trim(df[df.device_id.isin(sel)], rng)
        if df.empty:
            return dbc.Alert("Brak danych w wybranym zakresie.", color="info")
        gws = ", ".join(q("SELECT DISTINCT gateway_id FROM rx").gateway_id)
        df["czas"] = df.received_at.dt.tz_convert(TZ)
        rows = [html.P(f"Bramka: {gws}. Linie to mediana kroczą z 6 ostatnich ramek.",
                       className="text-body-secondary")]
        for col, title in (("rssi", "RSSI [dBm]"), ("snr", "SNR [dB]")):
            df[col + "_m"] = df.groupby("device_id")[col].transform(lambda s: s.rolling(6, min_periods=1).median())
            line = px.line(df, x="czas", y=col + "_m", color="device_id", color_discrete_map=colors,
                           labels={col + "_m": title, "device_id": "", "czas": ""}, title=title)
            box = px.box(df, x="device_id", y=col, color="device_id", color_discrete_map=colors,
                         labels={col: title, "device_id": ""}).update_layout(showlegend=False)
            rows.append(dbc.Row([
                dbc.Col(dbc.Card(dbc.CardBody(dcc.Graph(figure=style(line, theme, 360)))), md=8, className="mb-3"),
                dbc.Col(dbc.Card(dbc.CardBody(dcc.Graph(figure=style(box, theme, 360).update_layout(hovermode="closest")))),
                        md=4, className="mb-3")]))
        return rows

    # ---------- Anomalie ----------
    def robust(x, floor):  # przyczynowy odporny z-score: mediana i MAD z poprzednich 6 h
        med = x.rolling(36, min_periods=12).median().shift(1)
        scale = ((x - med).abs().rolling(36, min_periods=12).median() * 1.4826).shift(1)
        return (x - med).abs() / np.maximum(scale, floor)

    def anom_fig(a, b, sc, p, flag, thr, theme):
        s = (sc.index >= a) & (sc.index <= b)
        t, fl = sc.index[s].tz_convert(TZ), s & flag.values
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[.6, .4], vertical_spacing=.06)
        fig.add_scatter(x=t, y=p.temperature[s], name="T [°C]", line=dict(color="#1f77b4", width=1.5), row=1, col=1)
        fig.add_scatter(x=sc.index[fl].tz_convert(TZ), y=p.temperature[fl], mode="markers", name="alarm",
                        marker=dict(color="red", size=6), row=1, col=1)
        fig.add_scatter(x=t, y=sc[s], name="wynik MAD", line=dict(color="gray", width=1.2), row=2, col=1)
        fig.add_hline(y=thr, line_dash="dash", line_color="red", row=2, col=1)
        fig.update_yaxes(title_text="T [°C]", row=1, col=1).update_yaxes(title_text="wynik", row=2, col=1)
        return dcc.Graph(figure=style(fig, theme, 520), config={"displaylogo": False})

    def anomalies(theme):
        m = q("SELECT received_at, name, value FROM measurements WHERE device_id=:d "
              "AND name IN ('temperature','humidity')", d=ANOM_DEVICE)
        if m.empty:
            return dbc.Alert("Brak danych czujnika.", color="info")
        p = m.pivot_table(index="received_at", columns="name", values="value").resample("10min").mean().interpolate(limit=3)
        sc = np.maximum(robust(p.temperature, .15), robust(p.humidity, 1.0))
        train = sc[(sc.index < TRAIN_END) & ~((sc.index >= EXCL[0]) & (sc.index <= EXCL[1]))].dropna()
        thr = train.quantile(0.95)
        flag = sc > thr
        last = sc.dropna().index[-1]
        day = flag[flag.index > last - pd.Timedelta(hours=24)]
        n24 = int((day & ~day.shift(fill_value=False)).sum())
        cards = dbc.Row([
            card("Stan czujnika 4", "ALARM" if flag[last] else "OK", f"ostatni odczyt {last.tz_convert(TZ):%d.%m %H:%M}"),
            card("Epizody alarmu (24 h)", str(n24)),
            card("Próg wyniku", f"{thr:.1f}", "kwantyl 0,95 z danych do 23.12"),
            card("Detektor", "Mediana + MAD", "okno 6 h, T i RH")])
        head = html.Thead(html.Tr([html.Th(h) for h in ("Detektor", "F1 (test)", "Czułość", "Precyzja epizodów",
                                                         "Fałszywe epizody/dobę", "Alarmy, dane rzeczywiste (test)", "Zdarzenie 17.12")]))
        table = dbc.Table([head, html.Tbody([html.Tr([html.Td(c) for c in r]) for r in MODELS])],
                          responsive=True, hover=True, className="mb-0 align-middle")
        return [cards,
                dbc.Card(dbc.CardBody([html.H5("Ostatnie 7 dni"), anom_fig(last - pd.Timedelta(days=7), last, sc, p, flag, thr, theme)]), className="mb-3"),
                dbc.Card(dbc.CardBody([html.H5("Zdarzenie rzeczywiste 17.12"),
                                       anom_fig(pd.Timestamp("2026-12-17 02:00", tz=TZ), pd.Timestamp("2026-12-18 02:00", tz=TZ), sc, p, flag, thr, theme)]), className="mb-3"),
                dbc.Card(dbc.CardBody([html.H5("Porównanie detektorów"), table,
                                       html.P("Różnice F1 między trzema pierwszymi detektorami nie są istotne statystycznie. "
                                              "Wyniki: model_anomalie.py (podział chronologiczny 60/20/20, anomalie wstrzyknięte).",
                                              className="text-body-secondary small mt-2 mb-0")]))]

    # ---------- Układ i wywołania ----------
    def layout():
        devs = all_devices()
        controls = dbc.Card(dbc.CardBody([
            html.Div(id="ts-controls", className="d-flex flex-wrap gap-3 mb-2", children=[
                btns("metric", [(v[0], k) for k, v in METRICS.items()], "temperature"),
                btns("mode", [("Razem", "together"), ("Osobno", "separate")], "together"),
                dbc.Switch(id="hourly", label="Średnia godzinowa", value=False)]),
            html.Div(className="d-flex flex-wrap gap-3", children=[
                btns("range", RANGES, "168"),
                btns("devices", [(d, d) for d in devs], devs, multi=True, wrap=True)])]),
            className="mb-3")
        return dbc.Container(fluid=True, className="py-3", style={"maxWidth": "1300px"}, children=[
            dbc.Row([dbc.Col(html.H3("Sieć LoRaWAN: pulpit")),
                     dbc.Col(dbc.Button(id="theme-btn", color="secondary", outline=True, size="sm"),
                             width="auto")], align="center", className="mb-2"),
            dbc.Tabs(id="tab", active_tab="overview", className="mb-3", children=[
                dbc.Tab(label="Przegląd", tab_id="overview"),
                dbc.Tab(label="Szeregi czasowe", tab_id="series"),
                dbc.Tab(label="Łącze radiowe", tab_id="radio"),
                dbc.Tab(label="Anomalie", tab_id="anomalies")]),
            html.Div(controls, id="controls"),
            dcc.Loading(html.Div(id="content"), type="dot"),
            dcc.Store(id="theme", storage_type="local", data="light")])

    app.layout = layout

    @app.callback(Output("theme", "data"), Input("theme-btn", "n_clicks"),
                  State("theme", "data"), prevent_initial_call=True)
    def flip(_, theme):
        return "dark" if theme == "light" else "light"

    app.clientside_callback(
        """function(t){document.documentElement.setAttribute('data-bs-theme', t);
           return t === 'dark' ? '☀ Jasny motyw' : '☾ Ciemny motyw';}""",
        Output("theme-btn", "children"), Input("theme", "data"))

    @app.callback(Output("content", "children"), Output("controls", "style"),
                  Output("ts-controls", "style"), Input("tab", "active_tab"), Input("theme", "data"),
                  Input("range", "value"), Input("metric", "value"), Input("mode", "value"),
                  Input("hourly", "value"), Input("devices", "value"))
    def content(tab, theme, rng, metric, mode, hourly, sel):
        colors = {d: PALETTE[i % len(PALETTE)] for i, d in enumerate(all_devices())}
        sel = [d for d in all_devices() if d in (sel or [])]
        hide, show = {"display": "none"}, {}
        if tab == "overview":
            return overview(), hide, hide
        if tab == "anomalies":
            return anomalies(theme), hide, hide
        if tab == "series":
            return series(theme, rng, metric, mode, hourly, sel, colors), show, {}
        return radio(theme, rng, sel, colors), show, hide
