#!/usr/bin/env bash
set -euo pipefail
src="$(cd -- "$(dirname -- "$0")" && pwd)"
[[ -f "$src/tranquility.py" ]] || { echo 'Missing tranquility.py'; exit 1; }
command -v python >/dev/null || { echo 'Install Python first.'; exit 1; }
python - "$src" <<'PY'
import sys, os, shutil, pathlib, time, re
P=pathlib.Path
home=P.home(); src=P(sys.argv[1]); config=home/'.config/hypr'
# Locate an existing main configuration, never create a new Hyprland config.
mains=[p for p in (config/'hyprland.lua',config/'hyprland.conf') if p.is_file()]
if len(mains)!=1:
    raise SystemExit('Expected exactly one ~/.config/hypr/hyprland.lua or hyprland.conf. Resolve missing or ambiguous config first.')
main=mains[0]; ext=main.suffix
# Use a keybind file only if the main config explicitly references it.
content=main.read_text(); target=main
for candidate in (config/('config/keybinds'+ext), config/('keybinds'+ext)):
    if candidate.is_file():
        relative=str(candidate.relative_to(config).with_suffix(''))
        if relative in content or str(candidate) in content:
            target=candidate; break
text=target.read_text()
marker='-- Tranquility F1 toggle' if ext=='.lua' else '# Tranquility F1 toggle'
helper=home/'.local/bin/tranquility-toggle'
if marker not in text and re.search(r'\bF1\b', '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith(('#','--')))):
    raise SystemExit(f'F1 already appears in {target}. Choose a free key before installing.')
# Install files in user directories only.
data=home/'.local/share/tranquility'; bin=home/'.local/bin'; apps=home/'.local/share/applications'
for d in (data,bin,apps): d.mkdir(parents=True,exist_ok=True)
shutil.copy2(src/'tranquility.py',data/'tranquility.py')
launcher=bin/'tranquility'; launcher.write_text('#!/usr/bin/env bash\nexec /usr/bin/python "$HOME/.local/share/tranquility/tranquility.py" "$@"\n'); launcher.chmod(0o755)
helper.write_text('''#!/usr/bin/env bash
pidfile="$HOME/.cache/tranquility.pid"
[[ -r "$pidfile" ]] || exit 0
read -r pid < "$pidfile"
[[ "$pid" =~ ^[0-9]+$ ]] && (( pid > 1 )) || exit 0
[[ -r "/proc/$pid/cmdline" ]] || exit 0
tr '\\0' '\\n' < "/proc/$pid/cmdline" | grep -Fxq "$HOME/.local/share/tranquility/tranquility.py" || exit 0
kill -USR1 "$pid"
'''); helper.chmod(0o755)
(apps/'tranquility.desktop').write_text(f'''[Desktop Entry]
Name=Tranquility
Comment=Tranquility macro by sleepy™
Exec="{launcher}"
Icon=applications-games
Terminal=false
Type=Application
Categories=Game;
''')
if marker not in text:
    backup=target.with_name(target.name+'.tranquility-backup-'+str(time.time_ns()))
    shutil.copy2(target,backup)
    if ext=='.lua': line='hl.bind("F1", hl.dsp.exec_cmd("~/.local/bin/tranquility-toggle"))'
    else: line='bind = , F1, exec, ~/.local/bin/tranquility-toggle'
    with target.open('a') as f: f.write('\n'+marker+'\n'+line+'\n')
    print('Backup:',backup)
print('Installed. Keybind file:',target)
print('Reload Hyprland or restart your session. Open Tranquility from your app menu.')
PY
