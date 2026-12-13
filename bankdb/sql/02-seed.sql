-- Fictional data for the demo bank: ~1,000 customers, ~1,800 accounts, ~60,000 transactions
-- (last 12 months, relative to when the database was created), cards and loans.
-- Deterministic: setseed() fixes the random sequence, so every rebuild gives the same rows
-- (dates shift with the creation day). Phone numbers use the unassigned 000 block and emails
-- use example.com, so nothing points at real people.
SELECT setseed(0.42);

CREATE FUNCTION pg_temp.pick(items text[]) RETURNS text LANGUAGE sql VOLATILE AS
$$ SELECT items[1 + floor(random() * array_length(items, 1))::int] $$;

CREATE FUNCTION pg_temp.wpick(items text[], weights numeric[]) RETURNS text LANGUAGE plpgsql VOLATILE AS $$
DECLARE
  r   numeric := random() * (SELECT sum(w) FROM unnest(weights) w);
  acc numeric := 0;
BEGIN
  FOR i IN 1 .. array_length(items, 1) LOOP
    acc := acc + weights[i];
    IF r < acc THEN RETURN items[i]; END IF;
  END LOOP;
  RETURN items[array_length(items, 1)];
END $$;

-- ---------- branches ----------
INSERT INTO bank.branches (name, emirate, city, opened_on) VALUES
  ('Corniche',          'Abu Dhabi',      'Abu Dhabi',      '2004-03-14'),
  ('Khalifa City',      'Abu Dhabi',      'Abu Dhabi',      '2011-09-01'),
  ('Al Ain Central',    'Abu Dhabi',      'Al Ain',         '2007-05-20'),
  ('Downtown Dubai',    'Dubai',          'Dubai',          '2005-01-10'),
  ('Deira',             'Dubai',          'Dubai',          '2003-11-02'),
  ('Dubai Marina',      'Dubai',          'Dubai',          '2012-06-17'),
  ('Al Barsha',         'Dubai',          'Dubai',          '2015-02-08'),
  ('Sharjah Al Majaz',  'Sharjah',        'Sharjah',        '2008-04-27'),
  ('Ajman Corniche',    'Ajman',          'Ajman',          '2013-10-05'),
  ('Ras Al Khaimah',    'Ras Al Khaimah', 'Ras Al Khaimah', '2010-07-11'),
  ('Fujairah City',     'Fujairah',       'Fujairah',       '2014-12-01'),
  ('Umm Al Quwain',     'Umm Al Quwain',  'Umm Al Quwain',  '2016-03-22');

-- ---------- customers ----------
INSERT INTO bank.customers (full_name, gender, date_of_birth, nationality, emirate, segment,
                            kyc_status, risk_rating, email, phone, joined_on)
WITH base AS MATERIALIZED (
  SELECT g AS n,
         CASE WHEN random() < 0.56 THEN 'M' ELSE 'F' END AS gender,
         pg_temp.wpick(ARRAY['United Arab Emirates','India','Pakistan','Egypt','Philippines','Jordan',
                             'Lebanon','United Kingdom','Syria','Bangladesh','United States','France'],
                       ARRAY[34,15,8,8,7,5,4,5,4,4,3,3]) AS nationality,
         pg_temp.wpick(ARRAY['Abu Dhabi','Dubai','Sharjah','Ajman','Ras Al Khaimah','Fujairah','Umm Al Quwain'],
                       ARRAY[34,36,14,6,5,3,2]) AS emirate,
         pg_temp.wpick(ARRAY['Retail','Premium','Private','SME'], ARRAY[70,18,4,8]) AS segment,
         pg_temp.wpick(ARRAY['Verified','Pending','Expired'], ARRAY[88,7,5]) AS kyc_status,
         pg_temp.wpick(ARRAY['Low','Medium','High'], ARRAY[70,24,6]) AS risk_rating,
         (date '2026-01-01' - ((20 + floor(random() * 50)) * 365.25)::int) AS date_of_birth,
         (current_date - floor(random() * 365 * 15)::int) AS joined_on
  FROM generate_series(1, 1000) g
), named AS MATERIALIZED (
  SELECT b.*,
    CASE
      WHEN nationality IN ('United Arab Emirates','Egypt','Jordan','Lebanon','Syria') THEN
        CASE gender WHEN 'M' THEN pg_temp.pick(ARRAY['Ahmed','Mohammed','Khalid','Omar','Saeed','Hamdan','Rashid','Yousef','Ali','Faisal','Tariq','Hassan','Majid','Sultan','Karim','Nabil'])
                    ELSE pg_temp.pick(ARRAY['Fatima','Mariam','Aisha','Noora','Hessa','Layla','Sara','Reem','Shamma','Dana','Huda','Rania','Lina','Amal','Salma','Yasmin']) END
        || ' ' || pg_temp.pick(ARRAY['Al Mansoori','Al Hashimi','Al Zaabi','Al Suwaidi','Al Ketbi','Al Nuaimi','Al Falasi','Al Shamsi','Haddad','Khoury','Mansour','Saleh','Nasser','Farouk','Aziz','Hamdan'])
      WHEN nationality IN ('India','Pakistan','Bangladesh') THEN
        CASE gender WHEN 'M' THEN pg_temp.pick(ARRAY['Rahul','Arjun','Vikram','Imran','Bilal','Usman','Rohan','Anil','Faisal','Karan','Sanjay','Tanvir'])
                    ELSE pg_temp.pick(ARRAY['Priya','Ananya','Ayesha','Sana','Neha','Zara','Kavya','Meera','Hina','Nusrat','Divya','Farah']) END
        || ' ' || pg_temp.pick(ARRAY['Sharma','Nair','Iyer','Khan','Qureshi','Malik','Patel','Menon','Hossain','Rahman','Reddy','Chaudhry'])
      WHEN nationality = 'Philippines' THEN
        CASE gender WHEN 'M' THEN pg_temp.pick(ARRAY['Jose','Mark','Paolo','Carlo','Miguel','Ramon'])
                    ELSE pg_temp.pick(ARRAY['Maria','Angelica','Kristine','Joy','Camille','Patricia']) END
        || ' ' || pg_temp.pick(ARRAY['Santos','Reyes','Cruz','Bautista','Garcia','Mendoza','Villanueva','Ramos'])
      ELSE
        CASE gender WHEN 'M' THEN pg_temp.pick(ARRAY['James','Oliver','Thomas','Daniel','Lucas','Henry','Pierre','Michael'])
                    ELSE pg_temp.pick(ARRAY['Emma','Sophie','Charlotte','Olivia','Claire','Hannah','Julia','Grace']) END
        || ' ' || pg_temp.pick(ARRAY['Smith','Taylor','Brown','Wilson','Martin','Dubois','Clarke','Walker','Hughes','Bernard'])
    END AS full_name
  FROM base b
)
SELECT full_name, gender, date_of_birth, nationality, emirate, segment, kyc_status, risk_rating,
       lower(replace(full_name, ' ', '.')) || '.' || n || '@example.com',
       '+971 50 000 ' || lpad(n::text, 4, '0'),
       greatest(joined_on, date_of_birth + 18 * 365)
FROM named ORDER BY n;

-- ---------- accounts (1-3 per customer) ----------
INSERT INTO bank.accounts (customer_id, branch_id, account_number, account_type, currency, balance,
                           status, opened_on, closed_on)
WITH a AS MATERIALIZED (
  SELECT c.customer_id, c.segment, c.joined_on, k,
         (SELECT branch_id FROM bank.branches b WHERE b.emirate = c.emirate ORDER BY random() + c.customer_id * 0 LIMIT 1) AS branch_id,
         CASE WHEN k = 1 THEN pg_temp.wpick(ARRAY['Current','Salary'], ARRAY[45,55])
              ELSE pg_temp.wpick(ARRAY['Savings','Current','Fixed Deposit'], ARRAY[55,20,25]) END AS account_type,
         pg_temp.wpick(ARRAY['AED','USD','EUR'], ARRAY[85,12,3]) AS currency,
         pg_temp.wpick(ARRAY['Active','Dormant','Closed'], ARRAY[85,10,5]) AS status,
         random() AS r1, random() AS r2
  FROM bank.customers c
  CROSS JOIN LATERAL generate_series(1, 1 + floor(random() * 2.6 + c.customer_id * 0)::int) k
)
SELECT customer_id,
       coalesce(branch_id, 1),
       '10' || lpad(customer_id::text, 5, '0') || lpad(k::text, 2, '0') || lpad(floor(r1 * 1000)::text, 3, '0'),
       account_type,
       CASE WHEN account_type IN ('Salary') THEN 'AED' ELSE currency END,
       CASE WHEN status = 'Closed' THEN 0
            ELSE round((exp(r2 * 4.2) * 1500
                  * CASE segment WHEN 'Private' THEN 25 WHEN 'Premium' THEN 6 WHEN 'SME' THEN 8 ELSE 1 END
                  * CASE account_type WHEN 'Fixed Deposit' THEN 4 WHEN 'Savings' THEN 2 ELSE 1 END)::numeric, 2) END,
       status,
       joined_on + floor(r1 * greatest(current_date - joined_on, 1))::int,
       CASE WHEN status = 'Closed' THEN current_date - floor(r2 * 300)::int END
FROM a ORDER BY customer_id, k;
UPDATE bank.accounts SET closed_on = opened_on + 30 WHERE closed_on IS NOT NULL AND closed_on <= opened_on;

-- ---------- transactions (Active accounts, last 12 months) ----------
INSERT INTO bank.transactions (account_id, txn_ts, txn_type, direction, amount, channel,
                               merchant_category, description, status)
WITH t AS MATERIALIZED (
  SELECT a.account_id, a.account_type, a.opened_on,
         CASE WHEN a.account_type = 'Fixed Deposit' THEN pg_temp.wpick(ARRAY['Interest','Deposit'], ARRAY[70,30])
              WHEN a.account_type = 'Salary' THEN pg_temp.wpick(ARRAY['Card Purchase','Withdrawal','Transfer Out','Transfer In','Salary Credit','Fee'], ARRAY[44,14,14,6,16,6])
              ELSE pg_temp.wpick(ARRAY['Card Purchase','Withdrawal','Transfer Out','Transfer In','Deposit','Fee','Interest'], ARRAY[40,12,14,13,12,5,4]) END AS txn_type,
         now() - (random() * interval '365 days') AS txn_ts,
         pg_temp.pick(ARRAY['Groceries','Dining','Fuel','Travel','Electronics','Fashion','Utilities','Healthcare','Entertainment','Education']) AS category,
         random() AS r
  FROM bank.accounts a
  CROSS JOIN LATERAL generate_series(1, CASE WHEN a.account_type = 'Fixed Deposit' THEN 4
                                             ELSE 12 + floor(random() * 50 + a.account_id * 0)::int END) s
  WHERE a.status = 'Active'
)
SELECT account_id,
       greatest(txn_ts, opened_on::timestamptz),
       txn_type,
       CASE WHEN txn_type IN ('Deposit','Transfer In','Salary Credit','Interest') THEN 'Credit' ELSE 'Debit' END,
       round((CASE txn_type
         WHEN 'Card Purchase' THEN CASE category WHEN 'Travel' THEN 400 + r * 4500 WHEN 'Electronics' THEN 150 + r * 3500
                                                 WHEN 'Groceries' THEN 25 + r * 600 WHEN 'Fuel' THEN 60 + r * 220 ELSE 20 + r * 900 END
         WHEN 'Withdrawal'    THEN (1 + floor(r * 20)) * 100
         WHEN 'Transfer Out'  THEN 200 + r * 9000
         WHEN 'Transfer In'   THEN 200 + r * 12000
         WHEN 'Deposit'       THEN 500 + r * 20000
         WHEN 'Salary Credit' THEN 6000 + r * 42000
         WHEN 'Fee'           THEN pg_temp.pick(ARRAY['5','10','25','50','105'])::numeric
         WHEN 'Interest'      THEN 5 + r * 900
       END)::numeric, 2),
       CASE txn_type WHEN 'Card Purchase' THEN pg_temp.wpick(ARRAY['POS','Online'], ARRAY[65,35])
                     WHEN 'Withdrawal'    THEN pg_temp.wpick(ARRAY['ATM','Branch'], ARRAY[90,10])
                     WHEN 'Deposit'       THEN pg_temp.wpick(ARRAY['Branch','ATM','Mobile'], ARRAY[40,40,20])
                     WHEN 'Transfer Out'  THEN pg_temp.wpick(ARRAY['Mobile','Online','Branch'], ARRAY[60,32,8])
                     WHEN 'Transfer In'   THEN pg_temp.wpick(ARRAY['Mobile','Online','Branch'], ARRAY[55,37,8])
                     ELSE 'System' END,
       CASE WHEN txn_type = 'Card Purchase' THEN category END,
       CASE txn_type
         WHEN 'Card Purchase' THEN CASE category
              WHEN 'Groceries'     THEN pg_temp.pick(ARRAY['Fresh Market','City Hypermarket','Green Grocer','Daily Mart'])
              WHEN 'Dining'        THEN pg_temp.pick(ARRAY['Spice Route Restaurant','Harbour Cafe','Shawarma Corner','Bay Grill'])
              WHEN 'Fuel'          THEN pg_temp.pick(ARRAY['Desert Fuel Station','Highway Petrol','Express Fuel'])
              WHEN 'Travel'        THEN pg_temp.pick(ARRAY['SkyWays Airline','Oasis Hotels','Global Travel Agency'])
              WHEN 'Electronics'   THEN pg_temp.pick(ARRAY['TechZone','Gadget World','Digital Hub'])
              WHEN 'Fashion'       THEN pg_temp.pick(ARRAY['Style Avenue','Mode Boutique','Urban Wear'])
              WHEN 'Utilities'     THEN pg_temp.pick(ARRAY['Water & Electricity Authority','Telecom Bill Payment','District Cooling'])
              WHEN 'Healthcare'    THEN pg_temp.pick(ARRAY['Family Clinic','Care Pharmacy','City Hospital'])
              WHEN 'Entertainment' THEN pg_temp.pick(ARRAY['Cinema Plus','Fun City','StreamBox Subscription'])
              ELSE pg_temp.pick(ARRAY['Bright Minds School','Online Courses Co','University Bookstore']) END
         WHEN 'Withdrawal'    THEN 'Cash withdrawal'
         WHEN 'Transfer Out'  THEN pg_temp.pick(ARRAY['Transfer to own account','Rent payment','Family remittance','Transfer to friend','Credit card payment'])
         WHEN 'Transfer In'   THEN pg_temp.pick(ARRAY['Transfer from own account','Incoming transfer','Refund','Family transfer'])
         WHEN 'Deposit'       THEN 'Cash deposit'
         WHEN 'Salary Credit' THEN 'Monthly salary'
         WHEN 'Fee'           THEN pg_temp.pick(ARRAY['Monthly account fee','ATM fee','Card annual fee','Transfer fee','Statement fee'])
         ELSE 'Interest credit' END,
       pg_temp.wpick(ARRAY['Posted','Pending','Reversed'], ARRAY[96,3,1])
FROM t ORDER BY 2;

-- ---------- cards ----------
INSERT INTO bank.cards (account_id, card_type, network, masked_number, credit_limit, status, issued_on, expires_on)
WITH c AS MATERIALIZED (
  SELECT a.account_id, a.opened_on, a.status AS account_status, c.segment, kind, random() AS r
  FROM bank.accounts a
  JOIN bank.customers c USING (customer_id)
  CROSS JOIN LATERAL (VALUES ('Debit'), ('Credit')) v(kind)
  WHERE a.account_type IN ('Current','Salary')
)
SELECT account_id, kind,
       pg_temp.wpick(ARRAY['Visa','Mastercard'], ARRAY[60,40]),
       '**** ' || lpad(floor(random() * 10000)::text, 4, '0'),
       CASE WHEN kind = 'Credit' THEN (CASE segment WHEN 'Private' THEN 150000 WHEN 'Premium' THEN 60000
                                                    WHEN 'SME' THEN 50000 ELSE 15000 END * (0.5 + random()))::int::numeric END,
       CASE WHEN account_status = 'Closed' THEN 'Blocked'
            ELSE pg_temp.wpick(ARRAY['Active','Blocked','Expired'], ARRAY[90,4,6]) END,
       greatest(opened_on, current_date - floor(r * 1400)::int),
       greatest(opened_on, current_date - floor(r * 1400)::int) + 4 * 365
FROM c
WHERE (kind = 'Debit' AND r < 0.85) OR (kind = 'Credit' AND r < 0.40);

-- ---------- loans (~35% of customers) ----------
INSERT INTO bank.loans (customer_id, loan_type, principal, interest_rate, term_months, start_date,
                        outstanding_balance, status, days_past_due)
WITH l AS MATERIALIZED (
  SELECT c.customer_id, c.segment,
         CASE WHEN c.segment = 'SME' THEN pg_temp.wpick(ARRAY['SME','Personal'], ARRAY[80,20])
              ELSE pg_temp.wpick(ARRAY['Personal','Auto','Mortgage'], ARRAY[50,32,18]) END AS loan_type,
         pg_temp.wpick(ARRAY['Active','Closed','In Arrears','Defaulted'], ARRAY[78,12,7,3]) AS status,
         random() AS r1, random() AS r2
  FROM bank.customers c
  WHERE random() < 0.35 + c.customer_id * 0
), sized AS (
  SELECT l.*,
         CASE loan_type WHEN 'Personal' THEN 20000 + r1 * 230000 WHEN 'Auto' THEN 40000 + r1 * 210000
                        WHEN 'Mortgage' THEN 600000 + r1 * 3400000 ELSE 100000 + r1 * 1900000 END AS principal,
         CASE loan_type WHEN 'Personal' THEN 6.5 + r2 * 4 WHEN 'Auto' THEN 3.5 + r2 * 3
                        WHEN 'Mortgage' THEN 3.9 + r2 * 2 ELSE 7 + r2 * 5 END AS rate,
         CASE loan_type WHEN 'Personal' THEN 48 WHEN 'Auto' THEN 60 WHEN 'Mortgage' THEN 300 ELSE 84 END AS term,
         floor(r2 * 1800)::int AS age_days
  FROM l
)
SELECT customer_id, loan_type, round(principal::numeric, -3), round(rate::numeric, 2), term,
       current_date - age_days,
       CASE WHEN status = 'Closed' THEN 0
            ELSE round((principal * greatest(0.05, 1 - age_days / (term * 30.4)))::numeric, 2) END,
       status,
       CASE status WHEN 'In Arrears' THEN 1 + floor(random() * 89)::int
                   WHEN 'Defaulted'  THEN 90 + floor(random() * 270)::int ELSE 0 END
FROM sized ORDER BY customer_id;

ANALYZE;
