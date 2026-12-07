# COPR "make srpm" method runs: make -f .copr/Makefile srpm outdir=<dir> spec=<spec>
# (as root in a Fedora chroot, with network)
VERSION = $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' p2poolv2ctl.py)

srpm:
	dnf -y install git rpm-build
	git config --global --add safe.directory "$$PWD"
	test "$(VERSION)" = "$$(rpmspec -q --srpm --qf '%{version}' p2poolv2ctl.spec)" \
		|| { echo "p2poolv2ctl.py __version__ ($(VERSION)) and the spec Version differ"; exit 1; }
	git archive --prefix=p2poolv2ctl-$(VERSION)/ -o $(outdir)/p2poolv2ctl-$(VERSION).tar.gz HEAD
	rpmbuild -bs --define "_sourcedir $(outdir)" --define "_srcrpmdir $(outdir)" p2poolv2ctl.spec

.PHONY: srpm
