# Case study: numbers people can trust from plain-English questions

*A portfolio project on synthetic data. The company and users described here are fictional.*

## The problem

A shift manager wants to know how full a warehouse is. The data exists, but getting it means asking an analyst and waiting. Tools that turn English into SQL remove the wait and add a new risk: when the query is wrong, the manager gets a wrong number with a tidy chart and no way to tell.

The failure that matters is the query that runs, returns something plausible, and is wrong. One that crashes is only an inconvenience.

## What I chose to build

**Checks in code instead of a second AI opinion.** Asking another model "is this query right?" costs time and can be wrong in the same way. Whether a join repeats rows can be worked out from the query and the table keys, the same way every time.

**Profile first, then ask people only for meaning.** The app finds spelling variants, missing values and keys without help. It cannot know that status 3 means "down for repair", so that goes in a short file a person fills in. When a code has no entry, the assistant says so and does not guess.

**One agreed spelling, applied inside the query.** The raw tables stay untouched. Queries call `canon('orders.status', status)`, so the cleaning is visible in the SQL and easy to challenge.

**No answer is an allowed answer.** After three rejected drafts, the assistant shows no number.

## What it looks like on the demo data

The three warehouses have problems worth finding. Calgary's on-time rate falls to 68.8% in November while the other sites are above 90%. The same site logs the most repair hours that month. Laval is slower at packing and close to full.

The assistant reports that Calgary's two problems happen together. It does not claim one caused the other, because the data does not show that.

## How I know the checks work

I took 24 correct queries, broke them mechanically, and kept the broken versions that still ran and gave a wrong answer. Of the 48 with a kind of mistake the checks look for, 43 were stopped, and none of the correct queries was. The checks stopped none of the 36 with other kinds of mistake, such as a missing filter.

That second number decides the design. The checks cannot replace the "Measured" line and the visible query, which let the reader notice that the wrong question was answered.

A score for the live assistant is still to be recorded.

## What I would do with a real customer

1. Profile their tables and sit with one analyst for an hour to fill in the catalog. The unknown codes make a good agenda.
2. Collect the last 50 questions people asked that analyst, with the answers they got. That becomes the test set.
3. Track how often a reader opens the query or reports a wrong number, and which check would have caught it.
4. Add a check for each new kind of mistake that turns up more than once.
