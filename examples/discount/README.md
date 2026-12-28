# Discount example

A synthetic project with one deliberate defect. `BRD.xlsx` gives a 10 percent discount to orders above USD 100.00.
`services/discount.py` uses a threshold of USD 150.00, and the existing tests do not notice.

`BRD.csv`, `BRD.md` and `BRD.json` contain the same `BR-004` rule in the other supported formats.
Regenerate all four with `python scripts/make_example.py`.
