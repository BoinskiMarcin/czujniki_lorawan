# Kolektor LoRaWAN (TTN + IMGW)

## 1. Supabase
Utwórz projekt (region UE). Kliknij **Connect** i skopiuj adres **Session pooler**
(nie „Direct connection”, która wymaga IPv6). Wstaw w nim swoje hasło do bazy.

## 2. GitHub
Wgraj pliki z tego folderu do repozytorium.

## 3. Render
New → Web Service → wybierz repozytorium, plan Free.

- Build Command: `pip install -r requirements.txt`
- Start Command: `gunicorn app:app --workers 1 --threads 4 --timeout 90`

Zmienne środowiskowe:

| Nazwa | Wartość |
|---|---|
| DATABASE_URL | adres z Supabase |
| WEBHOOK_TOKEN | długi losowy ciąg |
| TTN_APP_ID | ID aplikacji, bez `@ttn` |
| TTN_API_KEY | klucz z prawem „Read application traffic” |
| IMGW_STATION_ID | 12250 (Toruń) lub inna stacja synoptyczna |

## 4. TTN
1. Integrations → Storage Integration → Activate.
2. Integrations → Webhooks → Add webhook → Custom webhook:
   - format JSON,
   - Base URL: `https://NAZWA.onrender.com`,
   - Additional header: `X-Token` = wartość WEBHOOK_TOKEN,
   - włącz **Uplink message**, ścieżka `/ttn`.

## 5. Monitor
W UptimeRobot dodaj monitor HTTP(s) na `https://NAZWA.onrender.com/health`, co 5 minut.

## Kontrola
Po około 20 minutach `/health` powinien pokazywać rosnące `uplinks` i `imgw_rows` > 0.
Sprawdzaj to przez pierwsze dni. W razie błędów zajrzyj do Logs w Renderze.

## Uruchomienie lokalne (opcjonalnie, baza SQLite)
    pip install -r requirements.txt
    WEBHOOK_TOKEN=test flask --app app run

## Pulpit
Adres główny usługi. Zakładki: Przegląd, Szeregi czasowe, Łącze radiowe; przycisk w rogu
przełącza motyw jasny/ciemny (wybór zapamiętuje przeglądarka). Czas na wykresach jest lokalny
(Europe/Warsaw), w bazie UTC. Urządzenia z listy `HIDDEN` w `dashboard.py` są zbierane, ale nie pokazywane.

Uwaga: stacja IMGW (Toruń) leży około 50 km od bramki, więc to tło pogodowe, nie dokładna referencja.
Bateria to procent z `last_battery_percentage` TTN (urządzenia nie podają napięcia).

## Zakładka „Anomalie”
Detektor mediana + MAD (okno 6 h, temperatura i wilgotność) na czujniku `milesight-temp-4`; próg to kwantyl 0,95
wyniku z danych sprzed 23.12, bez okna 17.12 10:00–16:00. Tabela porównawcza pochodzi z `model_anomalie.py`.
