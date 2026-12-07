# Used by the RPM (%make_install) and for installing by hand on other distros:
#   make install PREFIX=~/.local     then: make uninstall PREFIX=~/.local
PREFIX ?= /usr/local
PYTHON ?= python3
APP_ID = io.github.numycode.p2poolv2ctl
SHARE = $(DESTDIR)$(PREFIX)/share
BIN = $(DESTDIR)$(PREFIX)/bin
ASSETS = $(notdir $(wildcard assets/*))

install:
	install -Dm755 -t $(SHARE)/p2poolv2ctl p2poolv2ctl.py
	install -Dm644 -t $(SHARE)/p2poolv2ctl ui.py
	install -Dm644 -t $(SHARE)/p2poolv2ctl/assets $(addprefix assets/,$(ASSETS))
	install -d $(BIN)
	printf '#!/bin/sh\nexec %s %s/share/p2poolv2ctl/p2poolv2ctl.py "$$@"\n' '$(PYTHON)' '$(PREFIX)' > $(BIN)/p2poolv2ctl
	chmod 755 $(BIN)/p2poolv2ctl
	install -Dm644 data/$(APP_ID).desktop $(SHARE)/applications/$(APP_ID).desktop
	install -Dm644 assets/mark.svg $(SHARE)/icons/hicolor/scalable/apps/$(APP_ID).svg
	install -Dm644 data/$(APP_ID).metainfo.xml $(SHARE)/metainfo/$(APP_ID).metainfo.xml

# removes exactly the files install put there, by name
uninstall:
	rm -f $(BIN)/p2poolv2ctl $(SHARE)/applications/$(APP_ID).desktop \
	      $(SHARE)/icons/hicolor/scalable/apps/$(APP_ID).svg $(SHARE)/metainfo/$(APP_ID).metainfo.xml \
	      $(SHARE)/p2poolv2ctl/p2poolv2ctl.py $(SHARE)/p2poolv2ctl/ui.py \
	      $(addprefix $(SHARE)/p2poolv2ctl/assets/,$(ASSETS))
	rm -rf $(SHARE)/p2poolv2ctl/__pycache__
	rmdir $(SHARE)/p2poolv2ctl/assets $(SHARE)/p2poolv2ctl

.PHONY: install uninstall
