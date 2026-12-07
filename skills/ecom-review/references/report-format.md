# Review format

Use the user's language and requested level of detail. Default to the
following sections in order.

## Executive summary

Lead with the overall result and a scoreboard of revenue, orders, AOV and
customers for each available window. For any unavailable comparison, give
the absolute figures and the reason alongside them.

## Performance windows

Include the available 30d, 90d and 365d windows, or the one requested.
Show the KPI tree for revenue, orders and AOV with new, returning and
unidentified customers and adjustments where applicable.

Use 🟢, 🟡 and 🔴 for pass, watch and fail when a check measures the
branch. Use the worst applicable result, omit markers when all checks are
unavailable, and keep check IDs and severity labels internal. The checks
describe the supplied data range. Distinguish this from a finding about
the displayed window.

Report the measured revenue driver contributions. A negative mix effect
reflects a shift toward lower-value segments. The AOV effect combines
order-weighted changes in segment AOVs. Check the individual segment AOVs
before assigning a direction to any one segment.

Use the 365d monthly trend and repeat rate when available. State each
finding once, in the window with the clearest evidence. Put related checks
in one finding when they describe the same evidence.

## Action plan

Prioritize a few concrete actions supported by the findings. Give a time
horizon and success metric for each, plus any metric the action should
protect. When a hypothesis depends on external data, identify the evidence
needed to verify it. Engine action candidates are starting points for
investigation. Use measured amounts and report the scope they describe. Do
not estimate the revenue a fix would recover.

## Data notes

Give the data dates, currency, revenue basis, input grain and any relevant
warnings. If `metadata.currency` is null, say the currency is not specified
and use no currency symbol. Name unavailable measurements and their reasons. Describe how
the source handles refunds and cancellations when material.
