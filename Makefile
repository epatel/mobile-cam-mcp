HOST ?= ai
REMOTE_DIR ?= /home/epatel/mobile-cam

.PHONY: venv test run deploy logs tools tools_update

venv:
	uv venv -q venv --python 3.12
	uv pip install -q --python venv/bin/python -r requirements.txt pytest httpx

test:
	node tests/aspect.test.js
	venv/bin/python -m pytest -q tests

# Local dev server without auth on http://127.0.0.1:8097
run:
	MOBILE_CAM_ALLOW_NO_AUTH=1 venv/bin/python -m app.server

# Sync code, install deps, restart. First-time setup is in README.md.
deploy:
	rsync -az --delete --exclude venv --exclude .env --exclude __pycache__ \
		app deploy requirements.txt $(HOST):$(REMOTE_DIR)/
	ssh $(HOST) 'cd $(REMOTE_DIR) && venv/bin/pip install -q -r requirements.txt && sudo systemctl restart mobile-cam && sleep 1 && systemctl is-active mobile-cam'

logs:
	ssh $(HOST) 'journalctl -u mobile-cam -n 50 --no-pager'

# Agent tools (skills, cards) managed by ast: https://epatel.github.io/ai-setup-tool/
tools:
	@command -v ast >/dev/null || { echo "ast is not installed: see https://epatel.github.io/ai-setup-tool/"; exit 1; }
	ast status

tools_update:
	@command -v ast >/dev/null || { echo "ast is not installed: see https://epatel.github.io/ai-setup-tool/"; exit 1; }
	ast update
	git diff --stat
