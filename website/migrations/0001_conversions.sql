CREATE TABLE IF NOT EXISTS conversions (
  day TEXT NOT NULL,
  event TEXT NOT NULL,
  page TEXT NOT NULL,
  lang TEXT NOT NULL,
  source TEXT NOT NULL,
  clicks INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (day, event, page, lang, source)
) WITHOUT ROWID;
