# Interpreting the csv-insights report

Use this to decide which findings deserve a sentence in your answer. Mention at most 5, most important first.

## Data quality
- **Missing values**: < 5 % is usually harmless; 5–20 % – mention it if the column matters for the question;
  ≥ 20 % – always mention it, and say whether results using that column are reliable.
- **Duplicate rows**: any number > 0 is worth mentioning for transactional data (orders, events); for lookup
  tables it may be fine.
- **Constant columns** carry no information (e.g. a currency that is always "EUR"); mention them only if the user
  asked about data quality or wants to clean the file.
- **Identifier columns** (unique in every row) should not be summed, averaged or correlated.

## Distributions
- **Skew**: |skew| < 1 roughly symmetric; 1–2 moderately skewed; ≥ 2 strongly skewed – then the median describes a
  typical value better than the mean, say so.
- **Outliers** (outside 1.5 × IQR): a few can be real (one large order) or errors (an extra zero). Point to the
  maximum and suggest checking it; never delete data on your own.
- **Zeros** in amounts or quantities can mean "none" or "unknown" – mention many zeros if it changes the meaning.

## Relationships
- **|r| ≥ 0.98**: one column is probably computed from the other (e.g. revenue = units × price) – not an insight.
- **0.7 ≤ |r| < 0.98**: a strong linear relationship worth mentioning – but correlation is not causation.
- Correlations are only computed for numeric columns and only shown from |r| ≥ 0.7.

## Dates
- Report the covered period (from – to). Gaps, or a period much shorter than the user expects, are worth a sentence.

## Limits
- At most 200 000 rows and 25 columns are analyzed; the report says so if the file was larger.
- Types are inferred: numbers stored with a thousands separator or a unit ("1.200 €") are read as text.
