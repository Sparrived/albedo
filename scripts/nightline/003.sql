-- Do not send unsolicited notifications for pre-existing reports.
ALTER TABLE nightline.reports ADD COLUMN IF NOT EXISTS notify_pending boolean NOT NULL DEFAULT false;
