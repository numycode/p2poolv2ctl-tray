%global app_id io.github.numycode.p2poolv2ctl

Name:           p2poolv2ctl
Version:        0.1.1
Release:        1%{?dist}
Summary:        Tray app to run and update a testnet5 P2Poolv2 node and Bitcoin Core
License:        MIT AND OFL-1.1
URL:            https://github.com/numycode/p2poolv2ctl-tray
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  make
BuildRequires:  python3
BuildRequires:  desktop-file-utils
BuildRequires:  libappstream-glib
# the app calls into these system libraries through ctypes, so it needs Fedora's PySide6, not pip's
Requires:       python3
Requires:       python3-pyside6
Requires:       kf6-kwindowsystem
Requires:       layer-shell-qt
Requires:       systemd
# first-run setup builds Bitcoin Core from source (no release supports testnet5 yet)
Recommends:     git
Recommends:     cmake
Recommends:     gcc-c++
Recommends:     make
Recommends:     boost-devel
Recommends:     libevent-devel
Recommends:     zeromq-devel
Recommends:     sqlite-devel

%description
A KDE Plasma tray app for a P2Poolv2 mining node on testnet5 and the Bitcoin
Core node it depends on. It sets both up on first run, starts and stops them as
systemd user services, edits their configs, shows live logs, runs p2poolv2_cli
commands, and installs verified updates with rollback.

This project is 100% AI-written. Read it before you trust it with a node.

%prep
%autosetup

%build
# pure Python, nothing to build

%install
%make_install PREFIX=%{_prefix} PYTHON=%{python3}

%check
%{python3} p2poolv2ctl.py --selftest
desktop-file-validate %{buildroot}%{_datadir}/applications/%{app_id}.desktop
appstream-util validate-relax --nonet %{buildroot}%{_metainfodir}/%{app_id}.metainfo.xml

%files
%license LICENSE assets/Inter-LICENSE.txt assets/JetBrainsMono-LICENSE.txt
%doc README.md
%{_bindir}/%{name}
%{_datadir}/%{name}/
%{_datadir}/applications/%{app_id}.desktop
%{_datadir}/icons/hicolor/scalable/apps/%{app_id}.svg
%{_metainfodir}/%{app_id}.metainfo.xml

%changelog
* Mon Dec 07 2026 numycode - 0.1.1-1
- Centre the title beside the logo when both nodes are running

* Sun Dec 06 2026 numycode - 0.1.0-1
- First packaged release: first-run setup, Tools tab for p2poolv2_cli
