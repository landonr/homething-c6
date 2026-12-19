#!/usr/bin/env bash
# Give a fresh worktree what the case model needs and git does not track: the
# Python venv, the board STEP exports, and a seeded solid cache. Run once for
# each worktree. CASE_SRC overrides the checkout that the files come from.
set -euo pipefail

ROOT="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
SRC="${CASE_SRC:-$(git -C "$ROOT" worktree list --porcelain | sed -n '1s/^worktree //p')}"

if [[ "$SRC" == "$ROOT" ]]; then
	echo "error: $ROOT is the source checkout. Run this script in a worktree, or set CASE_SRC." >&2
	exit 1
fi
if [[ ! -x "$SRC/case/.venv/bin/python" ]]; then
	echo "error: no case/.venv in '$SRC'. Build it there first, or set CASE_SRC." >&2
	exit 1
fi

# The venv is read only for a case run, so one copy can serve every worktree.
LINK="$ROOT/case/.venv"
if [[ -L "$LINK" ]]; then
	rm "$LINK"
elif [[ -e "$LINK" ]]; then
	echo "kept the real $LINK"
fi
if [[ ! -e "$LINK" ]]; then
	ln -s "$SRC/case/.venv" "$LINK"
	echo "linked $LINK -> $SRC/case/.venv"
fi

# The board exports are copies and not links, because scripts/export-case-refs.sh
# writes them, and a link would let one worktree change the board of another.
for name in c6remote-board.step c6remote-board.glb; do
	if [[ ! -f "$SRC/case/board/$name" ]]; then
		echo "error: no case/board/$name in '$SRC'. Run scripts/export-case-refs.sh there." >&2
		exit 1
	fi
	cp -c "$SRC/case/board/$name" "$ROOT/case/board/$name" 2>/dev/null ||
		cp "$SRC/case/board/$name" "$ROOT/case/board/$name"
	echo "copied case/board/$name"
done
for path in c6remote-kicad/c6remote.kicad_pcb c6remote-kicad/export/c6remote-pos.csv; do
	if ! cmp -s "$SRC/$path" "$ROOT/$path"; then
		echo "WARNING: $path is not the same here and in $SRC."
		echo "         The copied STEP files can be for a different board. Run scripts/export-case-refs.sh here."
	fi
done

# Each worktree owns its cache directory, because a run removes the oldest
# entries of the directory that it writes. Every entry name is a hash of the
# inputs that made it, so a copied entry is safe for any checkout.
mkdir -p "$ROOT/case/.cache"
if [[ -d "$SRC/case/.cache" ]]; then
	count=0
	for entry in "$SRC/case/.cache"/*/; do
		[[ -d "$entry" ]] || continue
		name="$(basename "$entry")"
		[[ -e "$ROOT/case/.cache/$name" ]] && continue
		# -c makes an APFS clone, which takes no disk space until a file changes.
		cp -Rc "$entry" "$ROOT/case/.cache/$name" 2>/dev/null ||
			cp -R "$entry" "$ROOT/case/.cache/$name"
		count=$((count + 1))
	done
	echo "seeded case/.cache with $count entries from $SRC"
fi

"$LINK/bin/python" -c "import build123d" && echo "case/.venv imports build123d"
