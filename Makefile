.PHONY: build run restart check clean

CXX      ?= g++
CXXFLAGS := -O3 -std=c++17 -shared -fPIC -Wall -Wextra
ENGINE_SRC := src/trade_ichimoku/ichimoku_engine.cpp
ENGINE_OUT := src/trade_ichimoku/libichimoku.so

build:
	$(CXX) $(CXXFLAGS) $(ENGINE_SRC) -o $(ENGINE_OUT)

run: build
	PYTHONPATH=src .venv/bin/uvicorn trade_web.app:app --host 127.0.0.1 --port 8010 --reload

restart: build
	systemctl restart trade-api.service

check: build
	@for f in web/js/*.js; do node --check "$$f" && echo "OK $$f"; done
	PYTHONPATH=src .venv/bin/python3 -c "import trade_web.app; print('OK trade_web.app')"

clean:
	rm -f $(ENGINE_OUT)
