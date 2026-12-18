# make eval        the comparison in docs/eval-report.md (needs Ollama; about 2 hours)
# make eval-quick  the default model at the default budget, once
# Override:        make eval MODELS=gpt-oss-20b-16k BUDGETS=6000 REPEAT=1

MODELS ?= gpt-oss-20b-16k,devstral-small-2-16k
BUDGETS ?= 4000,8000
REPEAT ?= 2

.PHONY: test eval eval-quick

test:
	uv run pytest

eval:
	uv run python evals/suite.py --models $(MODELS) --budgets $(BUDGETS) \
		--repeat $(REPEAT) --report docs/eval-report.md
	uv run python evals/chart.py docs/eval-report.csv docs/m6-budget-sweep.csv \
		--out docs/quality-vs-budget.svg

eval-quick:
	uv run python evals/suite.py --report docs/eval-quick.md
