XBE_TITLE = Netloader\ probe
SRCS = $(CURDIR)/main.c
NXDK_DIR ?= $(HOME)/Projects/nxdk
NXDK_NET = y
OUTPUT_DIR = $(CURDIR)/../../build/netprobe

ifeq ($(NLR1_SERVER),)
$(error Set NLR1_SERVER to the host running host/nlserve.py)
endif
NLR1_PORT ?= 37100
CFLAGS += -DNLR1_SERVER_IP='"$(NLR1_SERVER)"' -DNLR1_SERVER_PORT=$(NLR1_PORT) \
	-I$(NXDK_DIR)/lib/net/nvnetdrv -Wall -Wextra

include $(NXDK_DIR)/Makefile
