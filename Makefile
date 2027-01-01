# work-state (`ws`) - what am I in the middle of, and what is it costing me?
#
# `make install` puts work-state.app in /Applications, registers it as a login item,
# and links the CLI onto PATH from inside the bundle. One installed artifact
# serves both surfaces, so the menu bar and the terminal can never be running
# different versions of the engine.

# A Command Line Tools newer than Xcode (here: Swift 6.4 beside Xcode's 6.3.2)
# hands Xcode's compiler the CLT SDK when nothing names one, and a fresh build
# dies compiling Package.swift. Naming the developer directory xcode-select
# already chose keeps the compiler and SDK a matched pair; where they already
# match, this changes nothing. A cached .build hides the problem entirely.
export DEVELOPER_DIR ?= $(shell xcode-select -p)

APP      := app/work-state.app
DEST     := /Applications/work-state.app
BUNDLE   := com.samiesmilz.workstate
# What the earlier names left behind on machines that installed them:
# wt-manager, then work-station. `make install` and `make uninstall` take these
# away; nothing else reads them.
OLD_DEST    := /Applications/wt-manager.app
OLD_AGENT   := $(HOME)/Library/LaunchAgents/com.samiesmilz.wtmanager.plist
OLD2_DEST   := /Applications/work-station.app
OLD2_AGENT  := $(HOME)/Library/LaunchAgents/com.samiesmilz.workstation.plist
OLD2_DAGENT := $(HOME)/Library/LaunchAgents/com.samiesmilz.workstation.daemon.plist
# Set while installing over a work-station whose daemon was on, so the
# work-state daemon is turned on in its place: a rename must not quietly
# switch off a service someone chose to run.
CARRY       := $(HOME)/Library/LaunchAgents/.work-state-carry-daemon
LOG      := $(HOME)/Library/Logs/work-state.log
AGENT    := $(HOME)/Library/LaunchAgents/$(BUNDLE).plist
DAEMON   := $(BUNDLE).daemon
DAGENT   := $(HOME)/Library/LaunchAgents/$(DAEMON).plist
DLOG     := $(HOME)/Library/Logs/work-state-daemon.log
BINDIR   := $(HOME)/.local/bin
LSREG    := /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

.PHONY: help build bundle install uninstall run cli check clean stop start login-on login-off retire-old daemon-on daemon-off daemon-status

help:
	@echo "make bundle     build work-state.app"
	@echo "make install    install to /Applications, run at login, link the CLI"
	@echo "                LOGIN=0 make install  installs without the login item"
	@echo "make stop       quit the app and keep it from returning until make start or next login"
	@echo "make start      launch it again"
	@echo "make login-off  stop launching it at login (leaves the app installed)"
	@echo "make login-on   launch it at login again"
	@echo "make cli        link only the CLI (no app)"
	@echo "make daemon-on  run the optional background service (launchd), for live updates"
	@echo "make daemon-off stop it and remove its launchd agent; everything still works"
	@echo "make uninstall  remove all of it"
	@echo "make run        run the app from the checkout"
	@echo "make check      exercise the engine without installing"

build:
	@swift build -c release --package-path app

bundle:
	@CONFIG=release app/Scripts/bundle.sh

# Every subcommand, against THIS copy of the engine - not whatever `ws` on
# PATH happens to point at. The symlink points into the installed bundle, so a
# check that ran `ws` would test the previously installed build and pass while
# the code in front of you is broken. That is exactly how a missing method
# shipped.
check:
	@python3 -c "import ast; [ast.parse(open(f).read()) for f in ('wtmanager.py','wsdaemon.py','wstask.py','wstmux.py','wsagent.py','wshooks.py','wshook.py','wsinbox.py','wsland.py','wsspace.py','fake_gh.py','mascot.py','companion_art.py','walk_art.py','menu_art.py')]" \
		&& echo "  parses"
	@python3 -m unittest -q test_wtmanager test_pr_history test_companion_art test_wsdaemon test_wstask test_wstmux test_wsagent test_wsland test_wsspace
	@swift test --package-path app
	@python3 mascot.py - > /dev/null && echo "  character exports"
	@python3 wtmanager.py --here --json > /dev/null && echo "  default view"
	@python3 wtmanager.py --here agent --no-size > /dev/null && echo "  agent"
	@python3 wtmanager.py --here reap > /dev/null && echo "  reap (dry run)"
	@python3 wtmanager.py --here clean --list-unknown > /dev/null && echo "  clean"
	@python3 wtmanager.py --here doctor > /dev/null && echo "  doctor"
	@python3 wtmanager.py --here size > /dev/null && echo "  size"
	@# The daemon is optional; asking after one that is not there must be an
	@# answer (exit 1, "not running"), never a traceback.
	@WS_SOCKET=/tmp/ws-check-$$$$.sock python3 wtmanager.py daemon status > /dev/null; \
		test $$? -eq 1 && echo "  daemon status (none running)"
	@echo "engine ok"

install: bundle
	@echo "==> installing to /Applications"
	@# launchctl unload only stops the copy it manages. One started any other
	@# way - double-clicked, an old login item - would survive and be joined by
	@# a second, giving two status items at once.
	@pkill -f '(wt-manager|work-station|work-state)\.app/Contents/MacOS/' 2>/dev/null || true
	@if [ -e "$(DEST)" ]; then rm -r "$(DEST)"; fi
	@if [ -e "$(OLD2_DAGENT)" ]; then touch "$(CARRY)"; fi
	@$(MAKE) --no-print-directory retire-old
	@cp -R $(APP) $(DEST)
	@# Replacing a bundle in place does not invalidate the LaunchServices icon
	@# cache, so re-register to force a re-read.
	@$(LSREG) -f $(DEST) 2>/dev/null || true
	@# The checkout copy declares the same bundle identifier, so leaving it
	@# behind gives LaunchServices two records for one app and either may win.
	@$(LSREG) -u "$(CURDIR)/$(APP)" 2>/dev/null || true
	@if [ -e "$(CURDIR)/$(APP)" ]; then rm -r "$(CURDIR)/$(APP)"; fi
	@$(MAKE) --no-print-directory cli DEST_ENGINE=$(DEST)/Contents/Resources/engine/wtmanager.py
	@# An always-running agent is a choice, not a given. LOGIN=0 installs the
	@# app and the CLI and leaves launching to `make start` or a double-click.
	@if [ "$(LOGIN)" = "0" ]; then \
		echo "==> not registering a login item (LOGIN=0); \`make start\` launches it"; \
		launchctl unload $(AGENT) 2>/dev/null || true; rm -f $(AGENT); \
		open $(DEST); \
	else \
		$(MAKE) --no-print-directory login-on; \
	fi
	@# Smoke-test what was actually installed. The app shells out to this exact
	@# file, and a failure here shows up as a traceback in the window rather
	@# than as a failed install, which is far harder to trace back to here.
	@printf "==> checking the installed engine... "
	@/usr/bin/python3 $(DEST)/Contents/Resources/engine/wtmanager.py --here agent --no-size \
		> /dev/null 2>/tmp/work-state-install-check.err \
		&& echo "ok" \
		|| { echo "FAILED"; tail -5 /tmp/work-state-install-check.err; exit 1; }
	@if [ -e "$(CARRY)" ]; then rm "$(CARRY)"; \
		echo "==> the work-station daemon was on; turning the work-state daemon on in its place"; \
		$(MAKE) --no-print-directory daemon-on; fi
	@echo "==> running. Wity is on screen; the CLI is \`ws\` (\`wt-manager\` still works)."

# Linked from inside the bundle when installed, from the checkout otherwise, so
# `ws` on PATH is always the same engine the menu bar is using.
DEST_ENGINE ?= $(CURDIR)/wtmanager.py
cli:
	@mkdir -p $(BINDIR)
	@ln -sf "$(DEST_ENGINE)" $(BINDIR)/ws
	@# The old name stays an alias, so scripts and muscle memory keep working.
	@ln -sf "$(DEST_ENGINE)" $(BINDIR)/wt-manager
	@echo "==> ws (and wt-manager) -> $(DEST_ENGINE)"
	@case ":$$PATH:" in *":$(BINDIR):"*) ;; \
		*) echo "    note: $(BINDIR) is not on your PATH" ;; esac

# The login item. KeepAlive is false on purpose: quitting from the menu must
# quit, and launchd must not bring it back until the next login or `make start`.
login-on:
	@echo "==> registering login item"
	@mkdir -p $(HOME)/Library/LaunchAgents
	@/usr/libexec/PlistBuddy -c "Clear dict" \
		-c "Add :Label string $(BUNDLE)" \
		-c "Add :ProgramArguments array" \
		-c "Add :ProgramArguments:0 string $(DEST)/Contents/MacOS/work-state" \
		-c "Add :RunAtLoad bool true" \
		-c "Add :KeepAlive bool false" \
		-c "Add :ProcessType string Interactive" \
		-c "Add :StandardOutPath string $(LOG)" \
		-c "Add :StandardErrorPath string $(LOG)" \
		$(AGENT) >/dev/null
	@launchctl unload $(AGENT) 2>/dev/null || true
	@launchctl load $(AGENT)

login-off:
	@launchctl unload $(AGENT) 2>/dev/null || true
	@if [ -e "$(AGENT)" ]; then rm "$(AGENT)"; fi
	@echo "==> no longer launched at login. it is still installed; \`make start\` runs it."

# Stop means stop: unload the agent so launchd forgets it for this session,
# then end every copy however it was started. `make start` or the next login
# brings it back.
stop:
	@launchctl unload $(AGENT) 2>/dev/null || true
	@pkill -f '(wt-manager|work-station|work-state)\.app/Contents/MacOS/' 2>/dev/null || true
	@echo "==> stopped. \`make start\` runs it again$$( [ -e "$(AGENT)" ] && echo ', as will the next login' )."

start:
	@if [ -e "$(AGENT)" ]; then launchctl load $(AGENT) 2>/dev/null || open $(DEST); else open $(DEST); fi
	@echo "==> running."

uninstall:
	@pkill -f '(wt-manager|work-station|work-state)\.app/Contents/MacOS/' 2>/dev/null || true
	@launchctl unload $(AGENT) 2>/dev/null || true
	@if [ -e "$(AGENT)" ]; then rm "$(AGENT)"; fi
	@$(MAKE) --no-print-directory daemon-off >/dev/null
	@if [ -e "$(DEST)" ]; then rm -r "$(DEST)"; fi
	@if [ -L "$(BINDIR)/ws" ]; then rm "$(BINDIR)/ws"; fi
	@if [ -L "$(BINDIR)/wt-manager" ]; then rm "$(BINDIR)/wt-manager"; fi
	@$(MAKE) --no-print-directory retire-old
	@echo "==> removed the app, the login item and the CLI link."
	@echo "    deliberately left behind, so a reinstall picks up where it left off:"
	@printf "      %-40s %s\n" "~/.cache/wt-manager" "$$(du -sh $(HOME)/.cache/wt-manager 2>/dev/null | cut -f1 || echo 0B) of caches — \`python3 wtmanager.py config --clear-cache\` or rm -r"
	@printf "      %-40s %s\n" "~/.config/wt-manager/config.json" "your roots and base pins"
	@printf "      %-40s %s\n" "~/Library/Logs/work-state.log" "$$(du -sh $(LOG) 2>/dev/null | cut -f1 || echo 0B) of log"

run: bundle
	@$(APP)/Contents/MacOS/work-state

clean:
	@swift package clean --package-path app 2>/dev/null || true
	@if [ -e "$(APP)" ]; then rm -r "$(APP)"; fi

# The installs under earlier names: their login items, daemon and apps. Settings are not touched -
# the app copies them across on first launch - and neither are the data
# folders, which keep the wt-manager name on purpose.
retire-old:
	@launchctl unload $(OLD_AGENT) 2>/dev/null || true
	@if [ -e "$(OLD_AGENT)" ]; then rm "$(OLD_AGENT)"; echo "==> removed the old wt-manager login item"; fi
	@if [ -e "$(OLD_DEST)" ]; then rm -r "$(OLD_DEST)"; echo "==> removed the old wt-manager.app"; fi
	@launchctl unload $(OLD2_AGENT) 2>/dev/null || true
	@if [ -e "$(OLD2_AGENT)" ]; then rm "$(OLD2_AGENT)"; echo "==> removed the old work-station login item"; fi
	@launchctl unload $(OLD2_DAGENT) 2>/dev/null || true
	@if [ -e "$(OLD2_DAGENT)" ]; then rm "$(OLD2_DAGENT)"; echo "==> removed the old work-station daemon"; fi
	@if [ -e "$(OLD2_DEST)" ]; then rm -r "$(OLD2_DEST)"; echo "==> removed the old work-station.app"; fi

# The daemon: optional, and off unless asked for. It runs the engine inside
# the installed bundle (or this checkout when nothing is installed), keeps the
# task store, and pushes changes to the app over a Unix socket. KeepAlive is
# true, unlike the app's login item: a service that a crash quietly ends is a
# window that silently stops updating. With it off, the app and the CLI run
# the engine themselves, as they always have.
DAEMON_ENGINE ?= $(if $(wildcard $(DEST)/Contents/Resources/engine/wsdaemon.py),$(DEST)/Contents/Resources/engine/wtmanager.py,$(CURDIR)/wtmanager.py)
daemon-on:
	@echo "==> registering the work-state daemon ($(DAEMON_ENGINE))"
	@mkdir -p $(HOME)/Library/LaunchAgents
	@/usr/libexec/PlistBuddy -c "Clear dict" \
		-c "Add :Label string $(DAEMON)" \
		-c "Add :ProgramArguments array" \
		-c "Add :ProgramArguments:0 string /usr/bin/env" \
		-c "Add :ProgramArguments:1 string python3" \
		-c "Add :ProgramArguments:2 string $(DAEMON_ENGINE)" \
		-c "Add :ProgramArguments:3 string daemon" \
		-c "Add :ProgramArguments:4 string run" \
		-c "Add :EnvironmentVariables dict" \
		-c "Add :EnvironmentVariables:PATH string /opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
		$(DAGENT) >/dev/null
	@# Two calls, not one: PlistBuddy on macOS 27 aborts (SIGABRT) when given
	@# 15 or more -c commands in a single run, after writing the file.
	@/usr/libexec/PlistBuddy \
		-c "Add :RunAtLoad bool true" \
		-c "Add :KeepAlive bool true" \
		-c "Add :ThrottleInterval integer 10" \
		-c "Add :ProcessType string Background" \
		-c "Add :StandardOutPath string $(DLOG)" \
		-c "Add :StandardErrorPath string $(DLOG)" \
		$(DAGENT) >/dev/null
	@launchctl unload $(DAGENT) 2>/dev/null || true
	@launchctl load $(DAGENT)
	@sleep 1; python3 $(DAEMON_ENGINE) daemon status || echo "    not answering yet; see $(DLOG)"

daemon-off:
	@launchctl unload $(DAGENT) 2>/dev/null || true
	@if [ -e "$(DAGENT)" ]; then rm "$(DAGENT)"; fi
	@echo "==> daemon off. the app and \`ws\` run the engine themselves."

daemon-status:
	@python3 wtmanager.py daemon status
