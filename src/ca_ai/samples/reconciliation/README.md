# Synthetic samples for GST/VAT reconciliation

SYNTHETIC SAMPLE DATA. Riverside Components Pvt Ltd (India) and Northgate Trading Ltd (UK) are fictitious, and so is every
supplier. Made by `scripts/make_recon_samples.py`; the expected results are in `expected_results.json`.

India: `riverside_gstr2b_032026_SYNTHETIC.json` (or the same data as `.xlsx`, portal-like layout) against
`riverside_purchase_register_032026_SYNTHETIC.xlsx` (the same register as `.csv`). Thirteen planted cases: 7 matched, 1 amount
difference, 2 in the books but not in GSTR-2B, 1 in GSTR-2B but not in the books, 1 probable match, 1 GSTIN mismatch, 1
duplicate in the books. Input tax credit at risk: 9,360.00. One supplier GSTIN (Brookside Services) is deliberately wrong.

UK: `northgate_vat_q4_gl_SYNTHETIC.csv` with `northgate_vat_q4_boxes_SYNTHETIC.csv` (or `..._mtd_SYNTHETIC.json`). The return leaves
the 60.00 VAT adjustment JNL-4001 out of box 4, so boxes 4, 5 and (informationally) 7 differ by 60.00.
`northgate_vat_q4_boxes_bad_arith_SYNTHETIC.csv` has box 3 = 3,400.00, so the arithmetic check fails.
