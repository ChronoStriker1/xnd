XBE_TITLE = Netloader
SRCS = $(CURDIR)/main.c $(CURDIR)/menu.c
NXDK_DIR ?= $(HOME)/Projects/nxdk
NXDK_SDL = y

OUTPUT_DIR = $(CURDIR)/../../build/netlaunch
BLOB = $(abspath $(CURDIR)/../../build/netdisk/netdisk_blob.h)
CFLAGS += -I$(dir $(BLOB)) -Wall -Wextra -Wno-format

include $(NXDK_DIR)/Makefile

FONTS = /usr/share/fonts/TTF/DejaVuSans.ttf /usr/share/fonts/TTF/DejaVuSans-Bold.ttf

all_local: all fonts

fonts:
	@mkdir -p $(OUTPUT_DIR)
	cp $(FONTS) $(OUTPUT_DIR)/
