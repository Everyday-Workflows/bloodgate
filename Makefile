export BLOOD_CC ?= $(shell which clang-19 clang 2>/dev/null | head -n 1)
BLOOD ?= $(shell which blood 2>/dev/null || echo $(HOME)/.local/opt/blood-0.0.25/blood)

.PHONY: check lint test build parity parity-gateway parity-bridge clean

check:
	$(BLOOD) check

lint:
	$(BLOOD) lint

test:
	$(BLOOD) test mcpkit
	$(BLOOD) test mcp_bridge

build:
	@mkdir -p build
	$(BLOOD) build mcp_gateway.main -o build/mcp-gateway
	$(BLOOD) build mcp_bridge.main -o build/mcp-bridge

parity-gateway: build
	python3 -B parity/mcp_gateway.py build/mcp-gateway

parity-bridge: build
	python3 -B parity/mcp_bridge.py build/mcp-bridge

parity: parity-gateway parity-bridge

clean:
	rm -rf build
