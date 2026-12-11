#!/usr/bin/env python3
"""
Fineract Large-Scale Data Generator
====================================
Generates realistic data at scale by calling Fineract's REST API.
Built for FINERACT-1238 and FSIP-9 migration testing.

Usage:
    python3 generate_data.py --base-url https://localhost:8443 --clients 50000
    python3 generate_data.py --help

Requirements:
    pip install faker requests
"""

import argparse
import json
import logging
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import requests
import urllib3
from faker import Faker

# Suppress SSL warnings for self-signed certs (Fineract dev default)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

fake = Faker()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("generate_data.log"),
    ],
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

class FineractClient:
    """Thin wrapper around Fineract's REST API."""

    def __init__(self, base_url, username, password, tenant="default", verify_ssl=False):
        self.base_url = base_url.rstrip("/")
        self.api = f"{self.base_url}/fineract-provider/api/v1"
        self.tenant = tenant
        self.verify = verify_ssl
        self.session = requests.Session()
        self.session.verify = self.verify
        self.session.headers.update({
            "fineract-platform-tenantid": self.tenant,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self.session.auth = (username, password)
        self._test_connection()

    def _test_connection(self):
        """Verify the connection works."""
        resp = self.session.get(f"{self.api}/offices", params={"limit": 1})
        resp.raise_for_status()
        log.info("Connected to Fineract at %s (tenant: %s)", self.base_url, self.tenant)

    def _post(self, path, data, params=None):
        """POST with retry logic."""
        url = f"{self.api}/{path}"
        for attempt in range(3):
            try:
                resp = self.session.post(url, json=data, params=params, timeout=60)
                if resp.status_code in (200, 201):
                    return resp.json()
                if resp.status_code == 403 and attempt < 2:
                    log.warning("403 on %s (attempt %d): %s", path, attempt + 1, resp.text[:500])
                    time.sleep(1)
                    continue
                log.error("POST %s → %s: %s", path, resp.status_code, resp.text[:1000])
                return None
            except requests.exceptions.RequestException as e:
                log.warning("Request failed (attempt %d): %s", attempt + 1, e)
                time.sleep(1)
        return None

    def _get(self, path, params=None):
        """GET with retry."""
        url = f"{self.api}/{path}"
        for attempt in range(3):
            try:
                resp = self.session.get(url, params=params, timeout=30)
                resp.raise_for_status()
                return resp.json()
            except requests.exceptions.RequestException as e:
                log.warning("GET %s failed (attempt %d): %s", path, attempt + 1, e)
                time.sleep(1)
        return None


# ---------------------------------------------------------------------------
# Setup: offices, loan products, savings products
# ---------------------------------------------------------------------------

class FineractSetup:
    """Create the reference data that clients and accounts depend on."""

    def __init__(self, client: FineractClient):
        self.client = client
        self.office_id = None
        self.loan_product_ids = []
        self.savings_product_id = None
        self.charge_ids = {}

    def setup_all(self):
        """Run all setup steps and return the ids the generator needs."""
        self.office_id = self._get_or_create_office()
        self._create_charges()
        self.loan_product_ids = self._create_loan_products()
        self.savings_product_id = self._create_savings_product()
        log.info(
            "Setup done — office=%s, loan_products=%s, savings_product=%s",
            self.office_id, self.loan_product_ids, self.savings_product_id,
        )
        return {
            "office_id": self.office_id,
            "loan_product_ids": self.loan_product_ids,
            "savings_product_id": self.savings_product_id,
        }

    def _get_or_create_office(self):
        """Use the head office (id 1)."""
        offices = self.client._get("offices")
        if offices:
            return offices[0]["id"]
        return 1

    def _create_charges(self):
        """Create a flat loan disbursement charge."""
        data = {
            "name": f"Disbursement Fee {fake.unique.random_int(1000, 99999)}",
            "chargeAppliesTo": 1,  # loan
            "currencyCode": "USD",
            "locale": "en",
            "amount": 100,
            "chargeTimeType": 1,  # disbursement
            "chargeCalculationType": 1,  # flat
            "chargePaymentMode": 0,  # regular
            "active": True,
        }
        result = self.client._post("charges", data)
        if result and "resourceId" in result:
            self.charge_ids["disbursement"] = result["resourceId"]
            log.info("Created disbursement charge id=%s", result["resourceId"])

    def _create_loan_products(self):
        """Create a few loan products with different terms."""
        products = []
        configs = [
            {"name": "Short Term Loan", "principal": 5000, "term": 6, "rate": 12},
            {"name": "Medium Term Loan", "principal": 20000, "term": 12, "rate": 10},
            {"name": "Long Term Loan", "principal": 50000, "term": 24, "rate": 8},
        ]
        for cfg in configs:
            suffix = fake.unique.random_int(1000, 99999)
            data = {
                "name": f"{cfg['name']} {suffix}",
                "shortName": f"L{suffix}",
                "currencyCode": "USD",
                "digitsAfterDecimal": 2,
                "inMultiplesOf": 0,
                "principal": cfg["principal"],
                "minPrincipal": 500,
                "maxPrincipal": cfg["principal"] * 5,
                "numberOfRepayments": cfg["term"],
                "minNumberOfRepayments": 1,
                "maxNumberOfRepayments": cfg["term"] * 2,
                "repaymentEvery": 1,
                "repaymentFrequencyType": 2,  # months
                "interestRatePerPeriod": cfg["rate"],
                "minInterestRatePerPeriod": 1,
                "maxInterestRatePerPeriod": 30,
                "interestRateFrequencyType": 2,  # per year
                "amortizationType": 1,  # equal installments
                "interestType": 0,  # declining balance
                "interestCalculationPeriodType": 1,  # same as repayment
                "isInterestRecalculationEnabled": False,
                "transactionProcessingStrategyCode": "mifos-standard-strategy",
                "daysInYearType": 365,
                "daysInMonthType": 30,
                "locale": "en",
                "dateFormat": "dd MMMM yyyy",
                "accountingRule": 1,  # none (keep it simple)
                "multiDisburseLoan": False,
            }
            result = self.client._post("loanproducts", data)
            if result and "resourceId" in result:
                products.append(result["resourceId"])
                log.info("Created loan product '%s' id=%s", cfg["name"], result["resourceId"])
        return products

    def _create_savings_product(self):
        """Create a basic savings product."""
        suffix = fake.unique.random_int(1000, 99999)
        data = {
            "name": f"Regular Savings {suffix}",
            "shortName": f"S{suffix}",
            "currencyCode": "USD",
            "digitsAfterDecimal": 2,
            "inMultiplesOf": 0,
            "nominalAnnualInterestRate": 5,
            "interestCompoundingPeriodType": 4,  # monthly
            "interestPostingPeriodType": 4,  # monthly
            "interestCalculationType": 1,  # daily balance
            "interestCalculationDaysInYearType": 365,
            "accountingRule": 1,  # none
            "locale": "en",
        }
        result = self.client._post("savingsproducts", data)
        if result and "resourceId" in result:
            log.info("Created savings product id=%s", result["resourceId"])
            return result["resourceId"]
        return None


# ---------------------------------------------------------------------------
# Data generator
# ---------------------------------------------------------------------------

class DataGenerator:
    """Generate clients, loans, savings, and transactions."""

    def __init__(self, client: FineractClient, setup_ids: dict):
        self.client = client
        self.office_id = setup_ids["office_id"]
        self.loan_product_ids = setup_ids["loan_product_ids"]
        self.savings_product_id = setup_ids["savings_product_id"]
        self.stats = {
            "clients": 0,
            "loans": 0,
            "loan_repayments": 0,
            "savings_accounts": 0,
            "savings_deposits": 0,
            "savings_withdrawals": 0,
            "errors": 0,
        }
        self.start_time = None

    def generate(self, num_clients, loans_per_client=4, repayments_per_loan=5,
                 savings_per_client=1, deposits_per_savings=3, batch_size=100):
        """Main generation loop."""
        self.start_time = time.time()
        log.info(
            "Starting generation: %d clients, ~%d loans, ~%d repayments, ~%d savings",
            num_clients,
            num_clients * loans_per_client,
            num_clients * loans_per_client * repayments_per_loan,
            num_clients * savings_per_client,
        )

        for batch_start in range(0, num_clients, batch_size):
            batch_end = min(batch_start + batch_size, num_clients)
            batch_num = (batch_start // batch_size) + 1
            total_batches = (num_clients + batch_size - 1) // batch_size

            log.info(
                "--- Batch %d/%d (clients %d–%d) ---",
                batch_num, total_batches, batch_start + 1, batch_end,
            )

            for i in range(batch_start, batch_end):
                try:
                    self._generate_one_client(
                        i + 1, loans_per_client, repayments_per_loan,
                        savings_per_client, deposits_per_savings,
                    )
                except Exception as e:
                    self.stats["errors"] += 1
                    log.error("Client %d failed: %s", i + 1, e)

                # Progress every 50 clients
                if (i + 1) % 50 == 0:
                    self._log_progress(i + 1, num_clients)

        self._log_final(num_clients)

    def _generate_one_client(self, client_num, num_loans, num_repayments,
                              num_savings, num_deposits):
        """Create one client with all their accounts and transactions."""

        # 1. Create client
        result = self._create_client()
        if not result:
            self.stats["errors"] += 1
            return
        client_id, activation_date = result

        # 2. Create loans
        for _ in range(num_loans):
            loan_id = self._create_and_disburse_loan(client_id, activation_date)
            if not loan_id:
                self.stats["errors"] += 1
                continue

            # 3. Make repayments
            for rep in range(num_repayments):
                if self._make_repayment(loan_id, rep + 1):
                    self.stats["loan_repayments"] += 1
                else:
                    self.stats["errors"] += 1

        # 4. Create savings accounts
        for _ in range(num_savings):
            result = self._create_savings(client_id, activation_date)
            if not result:
                self.stats["errors"] += 1
                continue
            savings_id, savings_activate_date = result

            # 5. Deposits and withdrawals (after activation)
            for d in range(num_deposits):
                if self._savings_deposit(savings_id, savings_activate_date):
                    self.stats["savings_deposits"] += 1
                else:
                    self.stats["errors"] += 1

            # One withdrawal per savings
            if self._savings_withdrawal(savings_id, savings_activate_date):
                self.stats["savings_withdrawals"] += 1

    def _create_client(self):
        """Create a single client. Returns (client_id, activation_date) or None."""
        today = datetime.now().date()
        activation_date = today - timedelta(days=random.randint(90, 730))
        data = {
            "officeId": self.office_id,
            "legalFormId": 1,  # 1 = Person
            "firstname": fake.first_name(),
            "lastname": fake.last_name(),
            "externalId": fake.uuid4(),
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "active": True,
            "activationDate": activation_date.strftime("%d %B %Y"),
            "mobileNo": "".join(c for c in fake.phone_number() if c.isdigit())[:15],
        }
        result = self.client._post("clients", data)
        if result and "clientId" in result:
            self.stats["clients"] += 1
            return result["clientId"], activation_date
        return None

    def _create_and_disburse_loan(self, client_id, client_activation_date):
        """Create a loan, approve it, and disburse it."""
        product_id = random.choice(self.loan_product_ids)
        principal = random.choice([1000, 2000, 5000, 10000, 20000])
        num_repayments = random.choice([3, 6, 9, 12])
        interest_rate = round(random.uniform(5, 18), 2)

        today = datetime.now().date()
        # Submit date must be after client activation
        earliest = client_activation_date + timedelta(days=1)
        latest = today - timedelta(days=60)
        if earliest >= latest:
            earliest = today - timedelta(days=90)
            latest = today - timedelta(days=30)
        days_range = (latest - earliest).days
        if days_range < 1:
            days_range = 1
        submit_date = earliest + timedelta(days=random.randint(0, days_range))
        approve_date = submit_date + timedelta(days=random.randint(1, 7))
        disburse_date = approve_date + timedelta(days=random.randint(1, 5))

        fmt = "%d %B %Y"

        # Apply
        loan_data = {
            "clientId": client_id,
            "productId": product_id,
            "principal": principal,
            "loanTermFrequency": num_repayments,
            "loanTermFrequencyType": 2,
            "numberOfRepayments": num_repayments,
            "repaymentEvery": 1,
            "repaymentFrequencyType": 2,
            "interestRatePerPeriod": interest_rate,
            "amortizationType": 1,
            "interestType": 0,
            "interestCalculationPeriodType": 1,
            "transactionProcessingStrategyCode": "mifos-standard-strategy",
            "expectedDisbursementDate": disburse_date.strftime(fmt),
            "submittedOnDate": submit_date.strftime(fmt),
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "loanType": "individual",
        }
        result = self.client._post("loans", loan_data)
        if not result or "loanId" not in result:
            return None
        loan_id = result["loanId"]

        # Approve
        approve_data = {
            "approvedOnDate": approve_date.strftime(fmt),
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
        }
        result = self.client._post(f"loans/{loan_id}", approve_data, params={"command": "approve"})
        if not result:
            return None

        # Disburse
        disburse_data = {
            "actualDisbursementDate": disburse_date.strftime(fmt),
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
        }
        result = self.client._post(f"loans/{loan_id}", disburse_data, params={"command": "disburse"})
        if not result:
            return None

        self.stats["loans"] += 1
        return loan_id

    def _make_repayment(self, loan_id, repayment_num):
        """Make one loan repayment."""
        # Get the loan schedule to find the right repayment date and amount
        loan = self.client._get(f"loans/{loan_id}", params={"associations": "repaymentSchedule"})
        if not loan or "repaymentSchedule" not in loan:
            return False

        periods = loan["repaymentSchedule"].get("periods", [])
        # Find the next due period (skip period 0 which is disbursement)
        due_period = None
        for p in periods:
            if p.get("period") and p.get("period") >= repayment_num:
                if p.get("totalDueForPeriod", 0) > 0 and not p.get("complete", False):
                    due_period = p
                    break

        if not due_period:
            return False

        amount = due_period.get("totalDueForPeriod", 0)
        if amount <= 0:
            return False

        # Build date from the period's due date array [year, month, day]
        due_date = due_period.get("dueDate", [])
        if len(due_date) >= 3:
            repay_date = datetime(due_date[0], due_date[1], due_date[2]).date()
            # Skip future dates — can't pay them yet
            if repay_date > datetime.now().date():
                return False
            date_str = repay_date.strftime("%d %B %Y")
        else:
            date_str = datetime.now().strftime("%d %B %Y")

        data = {
            "transactionDate": date_str,
            "transactionAmount": round(amount, 2),
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "paymentTypeId": 1,
        }
        result = self.client._post(
            f"loans/{loan_id}/transactions",
            data,
            params={"command": "repayment"},
        )
        return result is not None

    def _create_savings(self, client_id, client_activation_date):
        """Create, approve, and activate a savings account. Returns (savings_id, activate_date) or None."""
        today = datetime.now().date()
        # Submit must be after client activation
        earliest = client_activation_date + timedelta(days=1)
        latest = today - timedelta(days=30)
        if earliest >= latest:
            earliest = today - timedelta(days=60)
            latest = today - timedelta(days=10)
        days_range = (latest - earliest).days
        if days_range < 1:
            days_range = 1
        submit_date = earliest + timedelta(days=random.randint(0, days_range))
        approve_date = submit_date + timedelta(days=random.randint(1, 3))
        activate_date = approve_date + timedelta(days=random.randint(0, 2))
        fmt = "%d %B %Y"

        # Create
        data = {
            "clientId": client_id,
            "productId": self.savings_product_id,
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "submittedOnDate": submit_date.strftime(fmt),
            "externalId": fake.uuid4(),
        }
        result = self.client._post("savingsaccounts", data)
        if not result or "savingsId" not in result:
            return None
        savings_id = result["savingsId"]

        # Approve
        result = self.client._post(
            f"savingsaccounts/{savings_id}",
            {"approvedOnDate": approve_date.strftime(fmt), "dateFormat": "dd MMMM yyyy", "locale": "en"},
            params={"command": "approve"},
        )
        if not result:
            return None

        # Activate
        result = self.client._post(
            f"savingsaccounts/{savings_id}",
            {"activatedOnDate": activate_date.strftime(fmt), "dateFormat": "dd MMMM yyyy", "locale": "en"},
            params={"command": "activate"},
        )
        if not result:
            return None

        self.stats["savings_accounts"] += 1
        return savings_id, activate_date

    def _savings_deposit(self, savings_id, activate_date):
        """Make a deposit into savings."""
        amount = round(random.uniform(100, 10000), 2)
        today = datetime.now().date()
        # Transaction must be after activation
        days_since = (today - activate_date).days
        if days_since < 1:
            days_since = 1
        txn_date = activate_date + timedelta(days=random.randint(0, days_since))
        data = {
            "transactionDate": txn_date.strftime("%d %B %Y"),
            "transactionAmount": amount,
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "paymentTypeId": 1,
        }
        result = self.client._post(
            f"savingsaccounts/{savings_id}/transactions",
            data,
            params={"command": "deposit"},
        )
        return result is not None

    def _savings_withdrawal(self, savings_id, activate_date):
        """Make a withdrawal from savings (smaller than deposits). Uses today so it's after all deposits."""
        amount = round(random.uniform(10, 50), 2)  # small amount to avoid insufficient balance
        txn_date = datetime.now().date()
        data = {
            "transactionDate": txn_date.strftime("%d %B %Y"),
            "transactionAmount": amount,
            "dateFormat": "dd MMMM yyyy",
            "locale": "en",
            "paymentTypeId": 1,
        }
        result = self.client._post(
            f"savingsaccounts/{savings_id}/transactions",
            data,
            params={"command": "withdrawal"},
        )
        return result is not None

    def _log_progress(self, current, total):
        elapsed = time.time() - self.start_time
        rate = current / elapsed if elapsed > 0 else 0
        eta = (total - current) / rate if rate > 0 else 0
        log.info(
            "Progress: %d/%d clients (%.1f/s) | loans=%d repayments=%d savings=%d | ETA %.0fm",
            current, total, rate,
            self.stats["loans"], self.stats["loan_repayments"],
            self.stats["savings_accounts"], eta / 60,
        )

    def _log_final(self, total):
        elapsed = time.time() - self.start_time
        log.info("=" * 60)
        log.info("GENERATION COMPLETE in %.1f minutes", elapsed / 60)
        log.info("  Clients created:      %d", self.stats["clients"])
        log.info("  Loans disbursed:      %d", self.stats["loans"])
        log.info("  Loan repayments:      %d", self.stats["loan_repayments"])
        log.info("  Savings accounts:     %d", self.stats["savings_accounts"])
        log.info("  Savings deposits:     %d", self.stats["savings_deposits"])
        log.info("  Savings withdrawals:  %d", self.stats["savings_withdrawals"])
        log.info("  Errors:               %d", self.stats["errors"])
        log.info("  Rate:                 %.1f clients/s", total / elapsed if elapsed > 0 else 0)
        log.info("=" * 60)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Generate large-scale test data for Apache Fineract",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Small test run (100 clients, ~400 loans)
  python3 generate_data.py --base-url https://localhost:8443 --clients 100

  # Medium run (10K clients, ~40K loans)
  python3 generate_data.py --base-url https://localhost:8443 --clients 10000

  # Full scale (50K clients, ~200K loans, ~1M repayments)
  python3 generate_data.py --base-url https://localhost:8443 --clients 50000

  # Custom ratios
  python3 generate_data.py --base-url https://localhost:8443 --clients 50000 \\
      --loans-per-client 5 --repayments-per-loan 8 --deposits-per-savings 5
        """,
    )
    parser.add_argument("--base-url", default="https://localhost:8443",
                        help="Fineract base URL (default: https://localhost:8443)")
    parser.add_argument("--username", default="mifos",
                        help="Fineract username (default: mifos)")
    parser.add_argument("--password", default="password",
                        help="Fineract password (default: password)")
    parser.add_argument("--tenant", default="default",
                        help="Tenant identifier (default: default)")
    parser.add_argument("--clients", type=int, default=100,
                        help="Number of clients to create (default: 100)")
    parser.add_argument("--loans-per-client", type=int, default=4,
                        help="Loans per client (default: 4)")
    parser.add_argument("--repayments-per-loan", type=int, default=5,
                        help="Repayments per loan (default: 5)")
    parser.add_argument("--savings-per-client", type=int, default=1,
                        help="Savings accounts per client (default: 1)")
    parser.add_argument("--deposits-per-savings", type=int, default=3,
                        help="Deposits per savings account (default: 3)")
    parser.add_argument("--batch-size", type=int, default=100,
                        help="Log progress every N clients (default: 100)")
    parser.add_argument("--verify-ssl", action="store_true",
                        help="Verify SSL certificates (default: skip)")

    args = parser.parse_args()

    log.info("Fineract Data Generator")
    log.info("Target: %d clients, ~%d loans, ~%d repayments",
             args.clients,
             args.clients * args.loans_per_client,
             args.clients * args.loans_per_client * args.repayments_per_loan)

    # Connect
    client = FineractClient(
        args.base_url, args.username, args.password,
        tenant=args.tenant, verify_ssl=args.verify_ssl,
    )

    # Setup reference data
    setup = FineractSetup(client)
    setup_ids = setup.setup_all()

    if not setup_ids["loan_product_ids"]:
        log.error("No loan products created — check Fineract logs")
        sys.exit(1)
    if not setup_ids["savings_product_id"]:
        log.error("No savings product created — check Fineract logs")
        sys.exit(1)

    # Generate
    generator = DataGenerator(client, setup_ids)
    generator.generate(
        num_clients=args.clients,
        loans_per_client=args.loans_per_client,
        repayments_per_loan=args.repayments_per_loan,
        savings_per_client=args.savings_per_client,
        deposits_per_savings=args.deposits_per_savings,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    main()
