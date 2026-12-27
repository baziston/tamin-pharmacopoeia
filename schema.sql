-- ---------------------------------------------------------------------------
-- Darman Tamin pharmacopoeia — database schema (SQLite dialect)
-- ---------------------------------------------------------------------------
-- The source is the public drug list of the Tamin Social Security treatment
-- administration:  https://darman.tamin.ir/Forms/Public/Druglist.aspx
-- Every crawl writes a *run*; the drug rows are stored as a snapshot so that
-- price / coverage changes ("delta") between runs can be diffed.
-- ---------------------------------------------------------------------------

PRAGMA foreign_keys = ON;

-- One row per crawl execution.
CREATE TABLE IF NOT EXISTS crawl_run (
    run_id          INTEGER PRIMARY KEY,
    started_at      TEXT NOT NULL,          -- ISO-8601 UTC
    finished_at     TEXT,
    source_url      TEXT NOT NULL,
    page_last_update TEXT,                  -- "آخرین بروزرسانی : S-6" from the page header
    reported_rows   INTEGER,                -- "2599 ردیف" as the site reports it
    scraped_rows    INTEGER DEFAULT 0,      -- unique drug codes stored
    rows_seen       INTEGER DEFAULT 0,      -- every data row parsed (before de-duplication)
    duplicate_rows  INTEGER DEFAULT 0,      -- rows repeated with identical content
    conflict_rows   INTEGER DEFAULT 0,      -- codes repeated with different content
    status          TEXT DEFAULT 'running', -- running | ok | partial
    note            TEXT
);

-- The catalogue itself (one row per drug code, kept as the *latest* snapshot).
CREATE TABLE IF NOT EXISTS drug (
    code                TEXT PRIMARY KEY,   -- کد دارو
    name                TEXT NOT NULL,      -- نام دارو (generic + dose form, as published)
    name_norm           TEXT,               -- lowercased, whitespace-collapsed
    shape               TEXT,               -- TABLET / INJECTION / SYRUP ...
    insured             TEXT,               -- بیمه: است / نیست / صرفا مشمول یارانه دولت
    hospital_only       INTEGER,            -- بیمارستانی 0/1
    office_presence     INTEGER,            -- حضور در دفتر اسناد 0/1
    dossier_required    INTEGER,            -- پرونده ای 0/1
    prescribe_cap       TEXT,               -- سقف تجویز ("300", "طبق پرونده", ...)
    prescribe_cap_num   REAL,               -- numeric part of the cap, NULL if text
    special_disease     INTEGER,            -- صعب العلاج
    barcode_required    INTEGER,            -- نیاز به ثبت بارکد
    e_prescription_only INTEGER,            -- صرفا با تجویز الکترونیک
    price_without_subsidy INTEGER,          -- قیمت دارو بدون یارانه (ریال)
    org_share_percent   REAL,               -- درصد سازمان از قیمت بدون یارانه (NULL = طبق ضوابط)
    gov_subsidy         INTEGER,            -- یارانه دولت
    org_accepted_total  INTEGER,            -- جمع مورد قبول سازمان
    first_seen_run      INTEGER REFERENCES crawl_run(run_id),
    last_seen_run       INTEGER REFERENCES crawl_run(run_id),
    updated_at          TEXT
);

CREATE INDEX IF NOT EXISTS idx_drug_name ON drug(name_norm);
CREATE INDEX IF NOT EXISTS idx_drug_shape ON drug(shape);

-- Immutable history: what each run saw for each drug.
CREATE TABLE IF NOT EXISTS drug_snapshot (
    run_id              INTEGER NOT NULL REFERENCES crawl_run(run_id) ON DELETE CASCADE,
    code                TEXT NOT NULL,
    name                TEXT NOT NULL,
    insured             TEXT,
    hospital_only       INTEGER,
    office_presence     INTEGER,
    dossier_required    INTEGER,
    prescribe_cap       TEXT,
    special_disease     INTEGER,
    barcode_required    INTEGER,
    e_prescription_only INTEGER,
    price_without_subsidy INTEGER,
    org_share_percent   REAL,
    gov_subsidy         INTEGER,
    org_accepted_total  INTEGER,
    PRIMARY KEY (run_id, code)
);

-- Medical specialties (تخصص / فوق تخصص / فلوشیپ ...).
CREATE TABLE IF NOT EXISTS specialty (
    code    TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    name_norm TEXT
);

-- Which specialty may prescribe which drug, and since when.
--   relation = 'related'      -> تخصص های مرتبط     (DrugSpecList.aspx?Non=no)
--   relation = 'non_related'  -> تخصص های نامرتبط    (DrugSpecList.aspx?Non=yes)
CREATE TABLE IF NOT EXISTS drug_specialty (
    drug_code       TEXT NOT NULL REFERENCES drug(code) ON DELETE CASCADE,
    specialty_code  TEXT NOT NULL REFERENCES specialty(code) ON DELETE CASCADE,
    relation        TEXT NOT NULL CHECK (relation IN ('related','non_related')),
    status          TEXT,          -- فعال / غیرفعال
    status_date     TEXT,          -- as published (jalali, dd/mm/yyyy)
    run_id          INTEGER REFERENCES crawl_run(run_id),
    PRIMARY KEY (drug_code, specialty_code, relation)
);

CREATE INDEX IF NOT EXISTS idx_ds_spec ON drug_specialty(specialty_code, relation);

-- Filter dropdowns of the search form, dumped on every run (values + labels).
CREATE TABLE IF NOT EXISTS codebook (
    run_id  INTEGER NOT NULL REFERENCES crawl_run(run_id) ON DELETE CASCADE,
    list_name TEXT NOT NULL,     -- cmbBimeh, lstDrugShape, ...
    value     TEXT NOT NULL,
    label     TEXT NOT NULL,
    PRIMARY KEY (run_id, list_name, value)
);

-- ---------------------------------------------------------------------------
-- Delta view: what changed between the two most recent successful runs.
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_price_change AS
SELECT
    n.code,
    n.name,
    p.price_without_subsidy AS old_price,
    n.price_without_subsidy AS new_price,
    n.price_without_subsidy - p.price_without_subsidy AS diff,
    ROUND(100.0 * (n.price_without_subsidy - p.price_without_subsidy)
          / NULLIF(p.price_without_subsidy, 0), 2) AS diff_percent
FROM drug_snapshot n
JOIN drug_snapshot p
  ON p.code = n.code
 AND p.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1 OFFSET 1)
WHERE n.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1)
  AND p.price_without_subsidy <> n.price_without_subsidy;

-- Drugs that appeared or disappeared between those two runs.
CREATE VIEW IF NOT EXISTS v_new_or_removed_drug AS
SELECT 'added' AS change, n.code, n.name
FROM drug_snapshot n
WHERE n.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1)
  AND NOT EXISTS (SELECT 1 FROM drug_snapshot p
                  WHERE p.code = n.code
                    AND p.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1 OFFSET 1))
UNION ALL
SELECT 'removed', p.code, p.name
FROM drug_snapshot p
WHERE p.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1 OFFSET 1)
  AND NOT EXISTS (SELECT 1 FROM drug_snapshot n
                  WHERE n.code = p.code
                    AND n.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1));
