CREATE TABLE IF NOT EXISTS simgrid_events (
    event_id INTEGER PRIMARY KEY,
    event_name TEXT NOT NULL,
    command_channel INTEGER NOT NULL,
    announcement_channel INTEGER NOT NULL,
    announcement_message INTEGER,
    announcement_race_id INTEGER,
    active_race_id INTEGER,
    active_track TEXT,
    classes_json TEXT NOT NULL DEFAULT '[]',
    eligible_cars_json TEXT,
    fixed_setup INTEGER,
    start_time INTEGER,
    weather_json TEXT,
    weather_ready INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS simgrid_round_weather (
    event_id INTEGER NOT NULL,
    race_id INTEGER NOT NULL,
    weather_json TEXT NOT NULL,
    PRIMARY KEY (event_id, race_id),
    FOREIGN KEY (event_id) REFERENCES simgrid_events(event_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS simgrid_entrants (
    event_id INTEGER NOT NULL,
    discord_id TEXT NOT NULL,
    car_model TEXT,
    championship_class_id INTEGER,
    championship_class_name TEXT,
    PRIMARY KEY (event_id, discord_id),
    FOREIGN KEY (event_id) REFERENCES simgrid_events(event_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS simgrid_class_colors (
    event_id INTEGER NOT NULL,
    championship_class_id INTEGER NOT NULL,
    color TEXT NOT NULL,
    PRIMARY KEY (event_id, championship_class_id),
    FOREIGN KEY (event_id) REFERENCES simgrid_events(event_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS simgrid_car_class_colors (
    event_id INTEGER NOT NULL,
    car_class TEXT NOT NULL,
    color TEXT NOT NULL,
    PRIMARY KEY (event_id, car_class),
    FOREIGN KEY (event_id) REFERENCES simgrid_events(event_id) ON DELETE CASCADE
);

-- Manual events use negative event IDs. Imported SimGrid IDs are positive.
-- Keep IDs increasing in magnitude even after an event is deleted.
CREATE TABLE IF NOT EXISTS manual_event_id_sequence (
    id INTEGER PRIMARY KEY CHECK (id=1),
    next_id INTEGER NOT NULL
);
INSERT OR IGNORE INTO manual_event_id_sequence(id,next_id)
SELECT 1,COALESCE(MIN(event_id),0) FROM simgrid_events WHERE event_id<0;

CREATE TABLE IF NOT EXISTS manual_event_settings (
    event_id INTEGER PRIMARY KEY REFERENCES simgrid_events(event_id) ON DELETE CASCADE,
    scheduled INTEGER NOT NULL,
    end_time INTEGER,
    timezone_name TEXT NOT NULL DEFAULT 'UTC',
    override_race_id INTEGER,
    override_until INTEGER,
    last_started INTEGER NOT NULL DEFAULT 0,
    finished INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS manual_event_rounds (
    event_id INTEGER NOT NULL REFERENCES simgrid_events(event_id) ON DELETE CASCADE,
    race_id INTEGER NOT NULL,
    track TEXT NOT NULL,
    starts_at INTEGER,
    PRIMARY KEY (event_id, race_id)
);

CREATE TABLE IF NOT EXISTS simgrid_laps (
    event_id INTEGER NOT NULL,
    race_id INTEGER NOT NULL,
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
    PRIMARY KEY (event_id, race_id, user_id, class)
);

DROP TRIGGER IF EXISTS simgrid_laps_history_insert;
DROP TRIGGER IF EXISTS simgrid_laps_history_update;
CREATE TRIGGER simgrid_laps_history_insert AFTER INSERT ON simgrid_laps
WHEN NEW.lap_time > 0
BEGIN
    INSERT INTO all_time_laps (track,user_id,class,driver_name,car,lap_time,sector1,sector2,weather_wetness,air_temperature,configured_weather)
    VALUES (NEW.track,NEW.user_id,
        CASE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
            WHEN 'LMGT3' THEN 'GT3' WHEN 'HYPER' THEN 'HYPERCAR'
            WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
            ELSE UPPER(REPLACE(TRIM(NEW.class), ' ', '_')) END,
        NEW.driver_name,NEW.car,NEW.lap_time,NEW.sector1,NEW.sector2,NEW.weather_wetness,NEW.air_temperature,
        (SELECT weather_json FROM simgrid_round_weather WHERE event_id=NEW.event_id AND race_id=NEW.race_id))
    ON CONFLICT(track,user_id,class) DO UPDATE SET
        driver_name=excluded.driver_name,car=excluded.car,lap_time=excluded.lap_time,
        sector1=excluded.sector1,sector2=excluded.sector2,
        weather_wetness=excluded.weather_wetness,air_temperature=excluded.air_temperature,configured_weather=excluded.configured_weather
    WHERE excluded.lap_time < all_time_laps.lap_time;
END;

CREATE TRIGGER simgrid_laps_history_update AFTER UPDATE ON simgrid_laps
WHEN NEW.lap_time > 0
BEGIN
    INSERT INTO all_time_laps (track,user_id,class,driver_name,car,lap_time,sector1,sector2,weather_wetness,air_temperature,configured_weather)
    VALUES (NEW.track,NEW.user_id,
        CASE UPPER(REPLACE(TRIM(NEW.class), ' ', '_'))
            WHEN 'LMGT3' THEN 'GT3' WHEN 'HYPER' THEN 'HYPERCAR'
            WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
            ELSE UPPER(REPLACE(TRIM(NEW.class), ' ', '_')) END,
        NEW.driver_name,NEW.car,NEW.lap_time,NEW.sector1,NEW.sector2,NEW.weather_wetness,NEW.air_temperature,
        (SELECT weather_json FROM simgrid_round_weather WHERE event_id=NEW.event_id AND race_id=NEW.race_id))
    ON CONFLICT(track,user_id,class) DO UPDATE SET
        driver_name=excluded.driver_name,car=excluded.car,lap_time=excluded.lap_time,
        sector1=excluded.sector1,sector2=excluded.sector2,
        weather_wetness=excluded.weather_wetness,air_temperature=excluded.air_temperature,configured_weather=excluded.configured_weather
    WHERE excluded.lap_time < all_time_laps.lap_time;
END;
