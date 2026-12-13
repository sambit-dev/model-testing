-- Demo bank schema (fictional data for testing the chatbot's database tools).
-- Runs once, on an empty data directory (docker-entrypoint-initdb.d), as the owner role.
CREATE SCHEMA bank;
COMMENT ON SCHEMA bank IS 'Fictional retail bank (Demo Bank, UAE). All people, numbers and amounts are made up.';

CREATE TABLE bank.branches (
  branch_id   serial PRIMARY KEY,
  name        text NOT NULL,
  emirate     text NOT NULL,
  city        text NOT NULL,
  opened_on   date NOT NULL
);
COMMENT ON TABLE bank.branches IS 'Bank branches. Each account belongs to one branch.';

CREATE TABLE bank.customers (
  customer_id   serial PRIMARY KEY,
  full_name     text NOT NULL,
  gender        text NOT NULL CHECK (gender IN ('M','F')),
  date_of_birth date NOT NULL,
  nationality   text NOT NULL,
  emirate       text NOT NULL,
  segment       text NOT NULL CHECK (segment IN ('Retail','Premium','Private','SME')),
  kyc_status    text NOT NULL CHECK (kyc_status IN ('Verified','Pending','Expired')),
  risk_rating   text NOT NULL CHECK (risk_rating IN ('Low','Medium','High')),
  email         text NOT NULL,
  phone         text NOT NULL,
  joined_on     date NOT NULL
);
COMMENT ON TABLE bank.customers IS 'Bank customers (fictional people). segment: Retail, Premium, Private or SME.';
COMMENT ON COLUMN bank.customers.kyc_status IS 'Know-your-customer check: Verified, Pending or Expired.';
COMMENT ON COLUMN bank.customers.risk_rating IS 'AML risk rating: Low, Medium or High.';
COMMENT ON COLUMN bank.customers.emirate IS 'Emirate of residence.';

CREATE TABLE bank.accounts (
  account_id     serial PRIMARY KEY,
  customer_id    int NOT NULL REFERENCES bank.customers,
  branch_id      int NOT NULL REFERENCES bank.branches,
  account_number text NOT NULL UNIQUE,
  account_type   text NOT NULL CHECK (account_type IN ('Current','Savings','Salary','Fixed Deposit')),
  currency       text NOT NULL CHECK (currency IN ('AED','USD','EUR')),
  balance        numeric(14,2) NOT NULL,
  status         text NOT NULL CHECK (status IN ('Active','Dormant','Closed')),
  opened_on      date NOT NULL,
  closed_on      date
);
COMMENT ON TABLE bank.accounts IS 'Customer accounts. balance is the current balance in the account currency.';
COMMENT ON COLUMN bank.accounts.status IS 'Active, Dormant (no activity for 12+ months) or Closed (closed_on is set).';

CREATE TABLE bank.transactions (
  txn_id            bigserial PRIMARY KEY,
  account_id        int NOT NULL REFERENCES bank.accounts,
  txn_ts            timestamptz NOT NULL,
  txn_type          text NOT NULL CHECK (txn_type IN ('Deposit','Withdrawal','Transfer In','Transfer Out',
                                                    'Card Purchase','Salary Credit','Fee','Interest')),
  direction         text NOT NULL CHECK (direction IN ('Credit','Debit')),
  amount            numeric(14,2) NOT NULL CHECK (amount > 0),
  channel           text NOT NULL CHECK (channel IN ('Branch','ATM','Mobile','Online','POS','System')),
  merchant_category text,
  description       text NOT NULL,
  status            text NOT NULL CHECK (status IN ('Posted','Pending','Reversed'))
);
COMMENT ON TABLE bank.transactions IS 'Account transactions, last 12 months. amount is always positive: direction says whether money came in (Credit) or went out (Debit), in the account currency.';
COMMENT ON COLUMN bank.transactions.merchant_category IS 'Only for Card Purchase: Groceries, Dining, Fuel, Travel, Electronics, Fashion, Utilities, Healthcare, Entertainment, Education.';

CREATE TABLE bank.cards (
  card_id       serial PRIMARY KEY,
  account_id    int NOT NULL REFERENCES bank.accounts,
  card_type     text NOT NULL CHECK (card_type IN ('Debit','Credit')),
  network       text NOT NULL CHECK (network IN ('Visa','Mastercard')),
  masked_number text NOT NULL,
  credit_limit  numeric(12,2),
  status        text NOT NULL CHECK (status IN ('Active','Blocked','Expired')),
  issued_on     date NOT NULL,
  expires_on    date NOT NULL
);
COMMENT ON TABLE bank.cards IS 'Debit and credit cards. Only the last 4 digits are stored. credit_limit is set for credit cards only.';

CREATE TABLE bank.loans (
  loan_id             serial PRIMARY KEY,
  customer_id         int NOT NULL REFERENCES bank.customers,
  loan_type           text NOT NULL CHECK (loan_type IN ('Personal','Auto','Mortgage','SME')),
  principal           numeric(14,2) NOT NULL,
  interest_rate       numeric(5,2) NOT NULL,
  term_months         int NOT NULL,
  start_date          date NOT NULL,
  outstanding_balance numeric(14,2) NOT NULL,
  status              text NOT NULL CHECK (status IN ('Active','Closed','In Arrears','Defaulted')),
  days_past_due       int NOT NULL DEFAULT 0
);
COMMENT ON TABLE bank.loans IS 'Loans in AED. interest_rate is the annual rate in percent. days_past_due > 0 only for In Arrears / Defaulted.';

CREATE INDEX ON bank.accounts (customer_id);
CREATE INDEX ON bank.transactions (account_id, txn_ts);
CREATE INDEX ON bank.transactions (txn_ts);
CREATE INDEX ON bank.cards (account_id);
CREATE INDEX ON bank.loans (customer_id);
