# Fineract Large-Scale Data Generator

Generates realistic test data for [Apache Fineract](https://fineract.apache.org/) by calling its REST API.

Built for:
- **FINERACT-1238**: Automated Demo Data creation tooling (open 5 years, never built)
- **FSIP-9**: Testing MariaDB → PostgreSQL migration at scale

## Why

Fineract's integration tests seed only ~335 records (~30 MB). The FSIP-9 migration POC ([Abhishek's repo](https://github.com/Abhishek6122008/fineract-postgres-migration-poc)) was tested only on that data. Nobody knows how the migration behaves at real-world scale. This script fills that gap.

## What it creates

For each client, via Fineract's REST API:
- A **client** with Faker-generated name, phone number, unique external ID
- **4 loans** (configurable): applied → approved → disbursed → repayments on past due dates
- **1 savings account** (configurable): submitted → approved → activated → 3 deposits + 1 withdrawal

All data goes through Fineract's real API, so validations, audit trails, journal entries, and foreign keys are created by Fineract itself — identical to a real deployment.

| Scale | Clients | Loans | Repayments | Savings | Time |
|---|---|---|---|---|---|
| Test | 10 | 40 | ~160 | 10 | ~6 seconds |
| Small | 100 | 400 | ~1,500 | 100 | ~1 minute |
| Medium | 5,000 | 20,000 | ~75,000 | 5,000 | ~45 minutes |

## Prerequisites

- Docker Desktop (for running Fineract + MariaDB)
- Python 3.8+
- ~15 GB free disk space for the medium run

## Quick start

### 1. Start Fineract + MariaDB

```bash
git clone --branch 1.16.1 --depth 1 https://github.com/apache/fineract.git
cd fineract
./gradlew :fineract-provider:jibDockerBuild -x test
docker compose -f docker-compose.yml -f docker-compose-mariadb.yml up -d
```

Wait 2-3 minutes for Liquibase, then verify:

```bash
curl -k https://localhost:8443/fineract-provider/api/v1/offices \
  -H "fineract-platform-tenantid: default" \
  -u mifos:password
```

### 2. Install and run the generator

```bash
cd /path/to/fineract-data-generator
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Test with 10 clients first
python3 generate_data.py --base-url https://localhost:8443 --clients 10

# Then scale up
python3 generate_data.py --base-url https://localhost:8443 --clients 5000
```

### 3. Check database size

```bash
docker exec $(docker ps -q -f name=mariadb) mariadb -u root -pmysql -e \
  "SELECT table_schema, ROUND(SUM(data_length + index_length)/1024/1024, 2) AS 'Size_MB' \
   FROM information_schema.tables WHERE table_schema='fineract_default' GROUP BY table_schema;"
```

## Options

```
--base-url              Fineract URL (default: https://localhost:8443)
--username              API username (default: mifos)
--password              API password (default: password)
--tenant                Tenant ID (default: default)
--clients               Number of clients (default: 100)
--loans-per-client      Loans per client (default: 4)
--repayments-per-loan   Repayments per loan (default: 5)
--savings-per-client    Savings accounts per client (default: 1)
--deposits-per-savings  Deposits per savings (default: 3)
--batch-size            Progress log interval (default: 100)
--verify-ssl            Verify SSL certs (default: skip)
```

## How it works

1. **Setup**: creates 3 loan products (short/medium/long term) and 1 savings product
2. **Loop**: for each client — create client, create loans with full lifecycle, create savings with deposits
3. **Dates**: all dates are properly ordered (client activation → loan submit → approve → disburse → repayments; savings submit → approve → activate → deposits → withdrawal). Future repayment dates are skipped.
4. **Logging**: progress every 50 clients with rate and ETA; full summary at the end; `generate_data.log` for the full log

## Limitations

- All USD, one office, three loan products, one savings product
- No GL accounting configured on products
- No groups/centers with shared loans
- Only past-due repayments are made (future installments skipped)
- Not tested beyond Fineract 1.16.1

These don't affect migration testing — the migration cares about row counts, data types, foreign keys, sequences, and volume.

## For FSIP-9 migration testing

After generating data on MariaDB, run [Abhishek's migration POC](https://github.com/Abhishek6122008/fineract-postgres-migration-poc) on it and report to dev@fineract.apache.org:
- Database size (MB/GB)
- Row counts for key tables (clients, loans, transactions, journal entries)
- Offline copy time
- CDC cutover window
- Reconciliation results (pass/fail)
- Any failures or edge cases found at scale

## Related

- [FSIP-9 wiki page](https://cwiki.apache.org/confluence/spaces/FINERACT/pages/406622736/FSIP-9+Standardize+on+PostgreSQL)
- [dev@ thread: FSIP-9 next steps](https://lists.apache.org/thread/o1xg3zh429th89xcc3s5qnlb7z9mng86)
- [Migration POC](https://github.com/Abhishek6122008/fineract-postgres-migration-poc)
- [FINERACT-1238](https://issues.apache.org/jira/browse/FINERACT-1238): Automated Demo Data creation tooling

## License

Apache License 2.0
