NXDK_DIR ?= $(HOME)/Projects/nxdk
OUT = $(abspath $(CURDIR)/../../build/netdisk)

$(OUT)/netdisk_blob.h: $(OUT)/netdisk.dll $(CURDIR)/../../tools/pe2blob.py
	python3 $(CURDIR)/../../tools/pe2blob.py $< $@

$(OUT)/netdisk.dll: $(OUT)/module.obj
	lld -flavor link -machine:X86 -dll -noentry -nodefaultlib -base:0x00010000 \
		-out:$@ $< $(NXDK_DIR)/lib/xboxkrnl/libxboxkrnl.lib

$(OUT)/module.obj: module.c netdisk.h vnic.h
	@mkdir -p $(OUT)
	$(NXDK_DIR)/bin/nxdk-cc -O2 -Wall -Wextra -Wno-initializer-overrides -fno-stack-protector -mgeneral-regs-only -c -o $@ module.c

.PHONY: clean
clean:
	rm -rf $(OUT)
