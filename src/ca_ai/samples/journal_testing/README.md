# Journal testing validation pack (SYNTHETIC)

Northgate Trading Ltd is a made-up company: every name, number and amount here is fictitious.
Made by scripts/make_validation_pack.py (deterministic; the same files come out every time).

Period: 2025-04-01 to 2026-03-31, GBP, jurisdiction UK. Use the default parameters plus a large-amount threshold of 50,000.

Files
- northgate_gl_SYNTHETIC.csv, northgate_tb_SYNTHETIC.csv: the main pack. 661 journals; the trial balance rebuilt from them ties.
- northgate_gl_incomplete_SYNTHETIC.csv: the main journals without the two lines of JNL-0005. Completeness fails on accounts 6000 (+2,405.55) and 2300 (-2,405.55).
- northgate_gl_unbalanced_SYNTHETIC.csv: JNL-0007's credit is 2,407.71 instead of 2,407.77. Completeness fails (one unbalanced journal, account 2300 -0.06).
- expected_results.json: what each test must flag. 19 journals are planted; the rest is background that no test flags.

Planted journals and the tests that should flag them
- JT01 none in the main pack. JT02 JNL-0013 (Saturday). JT03 JNL-0014 (25 December). JT04 JNL-0015 (5,000.00).
- JT05 JNL-0016, JNL-0017 (last 5 days). JT06 JNL-0017 (entered 2026-04-14). JT07 JNL-0018 (entered 78 days late).
- JT08 PI-0151 (document dated 103 days before posting). JT09 JNL-0019, JNL-0020 (user tmorgan). JT10 JNL-0019, JNL-0021.
- JT11 JNL-0020, JNL-0022. JT12 JNL-0019, JNL-0020, JNL-0023, JNL-0025. JT13 PI-0152 and PI-0153 (duplicates).
- JT14 JNL-0024 ("adj"). JT15 JNL-0025 (suspense). JT16 SI-0183 is missing. JT17 SI-0181 (61,523.46). JT18 not applicable (no voucher flags in a file).

In Entryloc: Audit mode, Try with sample data, then Check against expected results. Or upload the files yourself with the same settings.
Please run your own firm's check as well: compare the working paper with the figures here.
