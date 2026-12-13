CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11

PREFIX ?= $(HOME)/.local
BINDIR ?= $(PREFIX)/bin
CONFIG_DIR ?= $(if $(XDG_CONFIG_HOME),$(XDG_CONFIG_HOME),$(HOME)/.config)
FREEZER_DIR ?= $(CONFIG_DIR)/rex/freezer

BUILD_DIR := build
TARGET := $(BUILD_DIR)/omp-freeze-stub

.PHONY: all build test install clean

all: build

build: $(TARGET)

$(TARGET): src/omp_freeze_stub.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -o $@ $<

test: build
	python3 tests/test_stub.py
	python3 tests/test_inspector.py

install: build
	./install.sh

clean:
	rm -rf $(BUILD_DIR)
