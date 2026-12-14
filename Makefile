.PHONY: help install auth board analyze report signals monitor web test docker-build docker-run clean

STID ?= 47206901
PY ?= ./venv/bin/python

help:
	@echo "NGAQuant v2"
	@echo ""
	@echo "  make auth      - 校验 / 保存 NGA Cookie"
	@echo "  make board     - 列出板块主题帖"
	@echo "  make analyze   - 抓取 + 分析 + 生成报告"
	@echo "  make report    - 用最新快照生成报告"
	@echo "  make signals   - 查看最新信号"
	@echo "  make monitor   - 定时监控"
	@echo "  make web       - 启动 Web 仪表盘"
	@echo "  make test      - 运行测试"
	@echo "  make install   - 安装依赖"

install:
	pip install -r requirements.txt

auth:
	$(PY) cli.py auth

board:
	$(PY) cli.py board --stid $(STID) --pages 2

analyze:
	$(PY) cli.py analyze --stid $(STID)

report:
	$(PY) cli.py report --stid $(STID) --print

signals:
	$(PY) cli.py signals --stid $(STID)

monitor:
	$(PY) cli.py monitor --stid $(STID) --interval 1800

web:
	./venv/bin/streamlit run web/app.py

test:
	$(PY) -m pytest tests/ -q

docker-build:
	docker build -t ngaquant:latest .

docker-run:
	docker-compose up -d

clean:
	rm -rf __pycache__ .pytest_cache output/*.md output/*.html
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
