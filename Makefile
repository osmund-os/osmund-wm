BLOOD ?= $(shell command -v blood 2>/dev/null || echo $(HOME)/.local/opt/blood-0.0.26/blood)
CC ?= clang
WAYLAND_PROTOCOLS ?= /usr/share/wayland-protocols
XDG_SHELL_XML ?= $(WAYLAND_PROTOCOLS)/stable/xdg-shell/xdg-shell.xml

BUILD_DIR := build
WM_BIN := $(BUILD_DIR)/osmund-wm
WM_OPTZ_BIN := $(BUILD_DIR)/osmund-wm-optz
MCP_BIN := $(BUILD_DIR)/osmund-wm-mcp
CLIENT_BIN := $(BUILD_DIR)/wl-bench-client

.PHONY: all check lint test build build-optz build-mcp client bench clean

all: build build-mcp

check:
	$(BLOOD) check

lint:
	$(BLOOD) lint

test:
	$(BLOOD) test

build:
	@mkdir -p $(BUILD_DIR)
	$(BLOOD) build osmund_wm.main --release --opt 3 -o $(WM_BIN)

build-optz:
	@mkdir -p $(BUILD_DIR)
	$(BLOOD) build osmund_wm.main --release --opt z -o $(WM_OPTZ_BIN)

build-mcp:
	@mkdir -p $(BUILD_DIR)
	$(BLOOD) build osmund_wm_mcp.main --release --opt 3 -o $(MCP_BIN)

client:
	@mkdir -p $(BUILD_DIR)/proto
	wayland-scanner client-header $(XDG_SHELL_XML) $(BUILD_DIR)/proto/xdg-shell-client-protocol.h
	wayland-scanner private-code $(XDG_SHELL_XML) $(BUILD_DIR)/proto/xdg-shell-protocol.c
	$(CC) -O2 -Wall -Wextra -I$(BUILD_DIR)/proto bench/wl_bench_client.c $(BUILD_DIR)/proto/xdg-shell-protocol.c -o $(CLIENT_BIN) -lwayland-client

bench: build build-optz build-mcp client
	python3 bench/run_benchmark.py

clean:
	rm -rf $(BUILD_DIR)
