# Example: Online Retail II (UCI)

## Dataset

UK-based online retailer, Dec 2009 - Dec 2011. ~1M transactions, ~5.9K customers.

- **Original source:** [UCI Machine Learning Repository - Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) (CC BY 4.0)
- **CSV mirror:** [Kaggle - Online Retail II UCI](https://www.kaggle.com/datasets/mashlyn/online-retail-ii-uci)

## Reproduce

1. Download `online_retail_II.csv` from Kaggle (or convert the UCI xlsx)
2. With the plugin installed (see the [main README](../../README.md)), put the CSV in your working directory and ask for "a business review of online_retail_II.csv", or run `/ecommerce-skills:ecom-review`
3. Output: `REVIEW.md` in current directory

Without an agent, `ecom review online_retail_II.csv --currency GBP` writes the underlying `review.json`.

## Output

See [REVIEW.md](./REVIEW.md) for the full generated report.

It was generated with claude-ecom 0.1.0, so a run with 0.3.0 will differ in places. The file has no currency column and its prices are in pounds sterling, which the 0.1.0 report shows as `$`; 0.3.0 reports the currency as unknown unless you say it is GBP. Revenue is quantity × price. Order-level checks (purchase interval, multi-item orders) are now computed per order, and year-over-year changes are reported only where the prior year is in the data.
