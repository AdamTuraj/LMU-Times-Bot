-- Drafts and finished events may share channels. Enabled events may not.
CREATE INDEX IF NOT EXISTS idx_event_command_channel ON simgrid_events(command_channel,enabled);
CREATE TRIGGER IF NOT EXISTS event_channels_insert BEFORE INSERT ON simgrid_events
WHEN NEW.enabled=1 AND EXISTS (
    SELECT 1 FROM simgrid_events e WHERE e.enabled=1 AND
    (e.command_channel IN (NEW.command_channel,NEW.announcement_channel) OR
     e.announcement_channel IN (NEW.command_channel,NEW.announcement_channel))
)
BEGIN
    SELECT RAISE(ABORT,'An enabled event already uses one of these channels');
END;
CREATE TRIGGER IF NOT EXISTS event_channels_update BEFORE UPDATE OF enabled,command_channel,announcement_channel ON simgrid_events
WHEN NEW.enabled=1 AND EXISTS (
    SELECT 1 FROM simgrid_events e WHERE e.enabled=1 AND e.event_id<>NEW.event_id AND
    (e.command_channel IN (NEW.command_channel,NEW.announcement_channel) OR
     e.announcement_channel IN (NEW.command_channel,NEW.announcement_channel))
)
BEGIN
    SELECT RAISE(ABORT,'An enabled event already uses one of these channels');
END;
