from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from blastmap.analysis import Comparison
from blastmap.repository import Repository
from blastmap.viewer import render

FILES = {
    "src/core/rules.ts": """export function normalizeRegion(region: string) {
  return region.trim().toUpperCase()
}

export function calculateRate(subtotal: number, region: string) {
  const market = normalizeRegion(region)
  return market === 'EU' ? subtotal * 1.2 : subtotal
}
""",
    "src/billing/quote.ts": """import { calculateRate } from '../core/rules'

export function quoteOrder(amount: number) {
  return calculateRate(amount, 'EU')
}
""",
    "src/billing/invoice.ts": """import { quoteOrder } from './quote'

export function issueInvoice(amount: number) {
  return { total: quoteOrder(amount) }
}
""",
    "src/orders/checkout.ts": """import { issueInvoice } from '../billing/invoice'

export function checkout(amount: number) {
  return { invoice: issueInvoice(amount) }
}
""",
    "src/commerce/preview.ts": """import { quoteOrder } from '../billing/quote'

export function previewOrder(amount: number) {
  return { total: quoteOrder(amount), pending: true }
}
""",
    "src/admin/reconcile.ts": """import { quoteOrder } from '../billing/quote'

export function reconcile(amount: number) {
  return { total: quoteOrder(amount), reconciled: true }
}
""",
    "src/http/routes.ts": """import { Router } from 'express'
import { checkout } from '../orders/checkout'
import { previewOrder } from '../commerce/preview'
import { issueInvoice } from '../billing/invoice'
import { reconcile } from '../admin/reconcile'

const router = Router()

function createOrder() {
  return checkout(100)
}
function getPreview() {
  return previewOrder(100)
}
function createInvoice() {
  return issueInvoice(100)
}
function postReconcile() {
  return reconcile(100)
}

router.post('/api/checkout', createOrder)
router.get('/api/preview', getPreview)
router.post('/api/invoices', createInvoice)
router.post('/admin/reconcile', postReconcile)

export { router }
""",
}


def create(root):
    root.mkdir(parents=True, exist_ok=False)

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.name", "BlastMap Demo")
    git("config", "user.email", "demo@localhost")
    git("config", "commit.gpgsign", "false")
    git("config", "core.autocrlf", "false")
    for name, source in FILES.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-qm", "Add sample checkout service")
    git("tag", "demo-base")
    rules = root / "src/core/rules.ts"
    rules.write_text(
        FILES["src/core/rules.ts"].replace("subtotal * 1.2", "subtotal * 1.23"),
        encoding="utf-8",
        newline="\n",
    )
    git("add", ".")
    git("commit", "-qm", "Adjust EU checkout rate")
    return Repository(root)


def main():
    parser = argparse.ArgumentParser(
        description="Create a sample repository and export its impact report"
    )
    parser.add_argument("repository", type=Path, help="new Git repository directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--benchmark", type=Path)
    args = parser.parse_args()
    repo = create(args.repository)
    comparison = Comparison(*repo.compare("demo-base", "HEAD"))
    title = "Checkout service"
    report = comparison.impact(title=title)
    if args.benchmark:
        report["benchmark"] = json.loads(args.benchmark.read_text(encoding="utf-8"))
    args.output.write_text(render(report), encoding="utf-8")


if __name__ == "__main__":
    main()
