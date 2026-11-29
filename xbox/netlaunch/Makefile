XBE_TITLE = Netloader
SRCS = $(CURDIR)/main.c
NXDK_DIR ?= $(HOME)/Projects/nxdk

OUTPUT_DIR = $(CURDIR)/../../build/netlaunch
BLOB = $(abspath $(CURDIR)/../../build/netdisk/netdisk_blob.h)
CFLAGS += -I$(dir $(BLOB)) -Wall -Wextra -Wno-format

include $(NXDK_DIR)/Makefile
