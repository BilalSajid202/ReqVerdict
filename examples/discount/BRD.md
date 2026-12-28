# Pricing BRD

This introduction is not a requirement, so it is imported as unapproved text.

## BR-004

Priority: critical

Orders above USD 100.00 receive a 10 percent discount.

| criterion_id | rule_id | domain | input_name | lower | upper | unit | operation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| AC-01 | R-01 | 0..1000000 | amount_cents | 0 | 10000 | USD_cent | 0 |
| AC-01 | R-02 | 0..1000000 | amount_cents | 10001 | 1000000 | USD_cent | floor(amount_cents × 10 / 100) |
