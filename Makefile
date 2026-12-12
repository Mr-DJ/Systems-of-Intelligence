PY := .venv/bin/python
UV := uv

.PHONY: setup hooks evals lint sim mock ingest daemon docs register connect clean

setup:
	$(UV) venv --python 3.11 .venv
	$(UV) pip install --python $(PY) -r requirements.txt
	$(MAKE) hooks

hooks:
	install -m 0755 .githooks/pre-commit .git/hooks/pre-commit
	install -m 0755 .githooks/pre-push .git/hooks/pre-push
	-git config --unset core.hooksPath 2>/dev/null
	@echo "git hooks installed in .git/hooks: direct commits/pushes to main are blocked"

evals:
	$(PY) -m pytest evals -q

lint:
	$(PY) tools/lint_vm.py flight_sw/ascent_v1.py step
	$(PY) tools/lint_vm.py flight_sw/ascent_v2.py step
	$(PY) tools/lint_vm.py flight_sw/site_autonomy_v1.py step_site

sim:
	$(PY) tools/sim_ascent.py flight_sw/ascent_v2.py

mock:
	$(PY) -m mock.mock_server

ingest:
	$(PY) -m ground_segment.ingestor

daemon:
	$(PY) -m ground_segment.daemon

docs:
	$(PY) tools/fetch_docs.py

register:
	bash scripts/register_team.sh "$(NAME)" "$(MEMBERS)"

connect:
	bash scripts/connect_spacerace.sh

clean:
	rm -rf .venv .pytest_cache __pycache__ ground_segment.db ground_segment.db-wal ground_segment.db-shm
