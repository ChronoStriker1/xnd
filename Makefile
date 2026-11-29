.PHONY: check test xbe

NXDK_DIR ?= $(HOME)/Projects/nxdk
export NXDK_DIR
export PATH := $(NXDK_DIR)/bin:$(PATH)

check: test
	python3 tools/verify_sources.py

test:
	python3 -m unittest discover -s tests

xbe:
	$(MAKE) -C xbox/netdisk $(CURDIR)/build/netdisk/netdisk_blob.h
	touch xbox/netlaunch/main.c
	$(MAKE) -C xbox/netlaunch all_local
	$(MAKE) -C xbox/attach
