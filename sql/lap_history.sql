-- Preserve the best available lap for each driver, track and class, including
-- when a current leaderboard is cleared or removed. Existing lap rows are the
-- only historical data that can be recovered during migration.
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS all_time_laps (
    track TEXT NOT NULL,
    user_id TEXT NOT NULL,
    class TEXT NOT NULL,
    driver_name TEXT NOT NULL,
    car TEXT NOT NULL,
    lap_time REAL NOT NULL,
    sector1 REAL,
    sector2 REAL,
    weather_wetness REAL,
    air_temperature REAL,
    configured_weather TEXT,
    PRIMARY KEY (track, user_id, class)
);

-- Keep startup backfills from restoring records removed by an administrator.
CREATE TABLE IF NOT EXISTS all_time_removals (
    track TEXT NOT NULL,
    user_id TEXT NOT NULL,
    class TEXT NOT NULL,
    PRIMARY KEY (track, user_id, class)
);
CREATE TABLE IF NOT EXISTS all_time_names (
    user_id TEXT PRIMARY KEY,
    driver_name TEXT NOT NULL
);

INSERT INTO all_time_laps (track, user_id, class, driver_name, car, lap_time, sector1, sector2, weather_wetness, air_temperature, configured_weather)
SELECT track, user_id, normalized_class, driver_name, car, lap_time, sector1, sector2, weather_wetness, air_temperature,
    (SELECT weather FROM leaderboards WHERE leaderboards.track=source.track)
FROM (SELECT track, user_id,
    CASE UPPER(REPLACE(TRIM(class), ' ', '_'))
        WHEN 'LMGT3' THEN 'GT3'
        WHEN 'HYPER' THEN 'HYPERCAR'
        WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
        ELSE UPPER(REPLACE(TRIM(class), ' ', '_'))
    END AS normalized_class,
    driver_name, car, lap_time, sector1, sector2, weather_wetness, air_temperature
FROM lap_times WHERE lap_time IS NOT NULL AND lap_time > 0) AS source
WHERE NOT EXISTS (SELECT 1 FROM all_time_removals AS removed
    WHERE removed.track=source.track AND removed.user_id=source.user_id AND removed.class=source.normalized_class)
ON CONFLICT(track, user_id, class) DO UPDATE SET
    driver_name=excluded.driver_name, car=excluded.car, lap_time=excluded.lap_time,
    sector1=excluded.sector1, sector2=excluded.sector2,
    weather_wetness=excluded.weather_wetness, air_temperature=excluded.air_temperature, configured_weather=excluded.configured_weather
WHERE excluded.lap_time < all_time_laps.lap_time;

DROP TRIGGER IF EXISTS lap_history_insert;
DROP TRIGGER IF EXISTS lap_history_update;
CREATE TRIGGER lap_history_insert AFTER INSERT ON lap_times
WHEN NEW.lap_time IS NOT NULL AND NEW.lap_time > 0
BEGIN
    INSERT INTO all_time_laps (track, user_id, class, driver_name, car, lap_time, sector1, sector2, weather_wetness, air_temperature, configured_weather)
    VALUES (NEW.track, NEW.user_id,
        CASE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
            WHEN 'LMGT3' THEN 'GT3'
            WHEN 'HYPER' THEN 'HYPERCAR'
            WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
            ELSE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
        END,
        NEW.driver_name, NEW.car, NEW.lap_time, NEW.sector1, NEW.sector2, NEW.weather_wetness, NEW.air_temperature,
        (SELECT weather FROM leaderboards WHERE track=NEW.track))
    ON CONFLICT(track, user_id, class) DO UPDATE SET
        driver_name=excluded.driver_name, car=excluded.car, lap_time=excluded.lap_time,
        sector1=excluded.sector1, sector2=excluded.sector2,
        weather_wetness=excluded.weather_wetness, air_temperature=excluded.air_temperature, configured_weather=excluded.configured_weather
    WHERE excluded.lap_time < all_time_laps.lap_time;
END;

CREATE TRIGGER lap_history_update AFTER UPDATE ON lap_times
WHEN NEW.lap_time IS NOT NULL AND NEW.lap_time > 0
BEGIN
    INSERT INTO all_time_laps (track, user_id, class, driver_name, car, lap_time, sector1, sector2, weather_wetness, air_temperature, configured_weather)
    VALUES (NEW.track, NEW.user_id,
        CASE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
            WHEN 'LMGT3' THEN 'GT3'
            WHEN 'HYPER' THEN 'HYPERCAR'
            WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
            ELSE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
        END,
        NEW.driver_name, NEW.car, NEW.lap_time, NEW.sector1, NEW.sector2, NEW.weather_wetness, NEW.air_temperature,
        (SELECT weather FROM leaderboards WHERE track=NEW.track))
    ON CONFLICT(track, user_id, class) DO UPDATE SET
        driver_name=excluded.driver_name, car=excluded.car, lap_time=excluded.lap_time,
        sector1=excluded.sector1, sector2=excluded.sector2,
        weather_wetness=excluded.weather_wetness, air_temperature=excluded.air_temperature, configured_weather=excluded.configured_weather
    WHERE excluded.lap_time < all_time_laps.lap_time;
END;
COMMIT;
