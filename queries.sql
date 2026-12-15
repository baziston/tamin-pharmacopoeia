-- ---------------------------------------------------------------------------
-- queries.sql — کوئری‌های آماده روی data/tamin.db
-- اجرا:  sqlite3 data/tamin.db < queries.sql
-- ---------------------------------------------------------------------------

-- ۱) وضعیت اجراها
SELECT run_id, started_at, status, reported_rows, scraped_rows, page_last_update
FROM crawl_run ORDER BY run_id DESC LIMIT 10;

-- ۲) دو اجرای موفق آخر
SELECT run_id, started_at, scraped_rows FROM crawl_run
WHERE status='ok' ORDER BY run_id DESC LIMIT 2;

-- ۳) همهٔ تغییرات قیمت بین دو اجرای آخر
WITH r AS (
  SELECT run_id, ROW_NUMBER() OVER (ORDER BY run_id DESC) AS n
  FROM crawl_run WHERE status='ok'
)
SELECT cur.code, cur.name,
       prev.price_without_subsidy AS قیمت_قبلی,
       cur.price_without_subsidy  AS قیمت_جدید,
       cur.price_without_subsidy - prev.price_without_subsidy AS اختلاف,
       ROUND(100.0 * (cur.price_without_subsidy - prev.price_without_subsidy)
             / NULLIF(prev.price_without_subsidy,0), 1) AS درصد
FROM drug_snapshot cur
JOIN r rc ON rc.run_id = cur.run_id AND rc.n = 1
JOIN drug_snapshot prev ON prev.code = cur.code
JOIN r rp ON rp.run_id = prev.run_id AND rp.n = 2
WHERE prev.price_without_subsidy <> cur.price_without_subsidy
ORDER BY ABS(cur.price_without_subsidy - prev.price_without_subsidy) DESC;

-- ۴) داروهای جدید و حذف‌شده بین دو اجرای آخر
SELECT 'جدید' AS نوع, cur.code, cur.name
FROM drug_snapshot cur
WHERE cur.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1)
  AND NOT EXISTS (SELECT 1 FROM drug_snapshot p
                  WHERE p.code = cur.code
                    AND p.run_id = (SELECT run_id FROM crawl_run WHERE status='ok'
                                    ORDER BY run_id DESC LIMIT 1 OFFSET 1))
UNION ALL
SELECT 'حذف‌شده', p.code, p.name
FROM drug_snapshot p
WHERE p.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1 OFFSET 1)
  AND NOT EXISTS (SELECT 1 FROM drug_snapshot c
                  WHERE c.code = p.code
                    AND c.run_id = (SELECT run_id FROM crawl_run WHERE status='ok'
                                    ORDER BY run_id DESC LIMIT 1));

-- ۵) تغییر در «صرفا با تجویز الکترونیک» — برای داروخانه مهم است
SELECT cur.code, cur.name, prev.e_prescription_only AS قبلی, cur.e_prescription_only AS جدید
FROM drug_snapshot cur
JOIN drug_snapshot prev ON prev.code = cur.code
WHERE cur.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1)
  AND prev.run_id = (SELECT run_id FROM crawl_run WHERE status='ok' ORDER BY run_id DESC LIMIT 1 OFFSET 1)
  AND COALESCE(prev.e_prescription_only,-1) <> COALESCE(cur.e_prescription_only,-1);

-- ۶) جست‌وجوی دارو با نام (نمونه)
SELECT code, name, prescribe_cap, price_without_subsidy, org_share_percent,
       gov_subsidy, org_accepted_total
FROM drug
WHERE name_norm LIKE '%atorvastatin%'
ORDER BY code;

-- ۷) داروهای «صعب‌العلاج»
SELECT code, name, prescribe_cap, price_without_subsidy
FROM drug WHERE special_disease = 1 ORDER BY name LIMIT 100;

-- ۸) داروهای نیازمند ثبت بارکد (برای چک‌لیست پذیرش نسخه)
SELECT code, name, prescribe_cap
FROM drug WHERE barcode_required = 1 ORDER BY name;

-- ۹) داروهایی که درصد سهم سازمان برایشان تعیین نشده (نماد «-» در سایت)
SELECT code, name, price_without_subsidy, org_accepted_total
FROM drug WHERE org_share_percent IS NULL ORDER BY name;

-- ۱۰) نقشهٔ تخصص ↔ دارو (بعد از --with-specialties)
SELECT s.name AS تخصص, COUNT(*) AS تعداد_دارو
FROM drug_specialty ds
JOIN specialty s ON s.code = ds.specialty_code
WHERE ds.relation = 'related'
GROUP BY s.name ORDER BY تعداد_دارو DESC LIMIT 30;
