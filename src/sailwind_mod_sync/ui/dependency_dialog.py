from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QMessageBox, QWidget

from sailwind_mod_sync.packs.dependencies import DependencyPlan


def dependency_lines(plan: DependencyPlan, display_name: Callable[[str], str]) -> list[str]:
    lines = []
    for guid in dict.fromkeys(plan.download + plan.update + plan.enable + plan.missing):
        if guid in plan.missing:
            action = "Missing"
        elif guid in plan.fetch:
            size = plan.fetch[guid].size
            action = f"Download {size / 1048576:.2f} MB" if size else "Download (size unknown)"
        elif guid in plan.cached:
            action = "Update from library" if guid in plan.update else "Add from library"
        elif guid in plan.enable:
            action = "Enable"
        else:
            action = "Add"
        if guid in plan.enable and action != "Enable":
            action += " and enable"
        line = f"{action} · {display_name(guid)} {plan.versions.get(guid, '')}".strip()
        if guid in plan.deferred:
            line += f" ({plan.deferred[guid]})"
        lines.append(line)
        for r in plan.reasons.get(guid, []):
            minimum = f" ≥ {r.minimum_version}" if r.minimum_version else ""
            lines.append(f"    {display_name(r.owner)} requires {r.guid}{minimum}")
    return [line for problem in plan.problems for line in problem.splitlines()] + lines


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def ask_dependents(name: str, dependents: list[str], action: str, parent: QWidget | None = None) -> bool | None:
    """Ask whether to ``action`` (Remove or Disable) the mods that depend on ``name`` too.

    True does it to them as well, False only to ``name``, None cancels.
    """
    single = len(dependents) == 1
    box = QMessageBox(
        QMessageBox.Icon.Question,
        f"{action} {name}",
        f"{_joined(dependents)} {'requires' if single else 'require'} {name} in order to work.",
        QMessageBox.StandardButton.NoButton,
        parent,
    )
    box.setInformativeText(f"Would you like to {action.lower()} {'it' if single else 'them'} too?")
    also = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    keep = box.addButton("Keep", QMessageBox.ButtonRole.NoRole)
    cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(also)
    box.setEscapeButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    if clicked is also:
        return True
    if clicked is keep:
        return False
    return None


def ask_enable_required(name: str, required: list[str], parent: QWidget | None = None) -> bool:
    """Ask whether to turn on the turned-off mods ``name`` requires along with it."""
    names = _joined(required)
    box = QMessageBox(QMessageBox.Icon.Question, f"Enable {name}", f"{name} requires {names}.",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
    box.setInformativeText(f"Do you wish to enable {names} too?")
    box.setDefaultButton(QMessageBox.StandardButton.Yes)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


def ask_dependencies(
    plan: DependencyPlan,
    name: str,
    display_name: Callable[[str], str],
    parent: QWidget | None = None,
    *,
    imported: bool = False,
) -> bool | None:
    """Ask whether to add what ``name`` needs: True adds it, False goes on without it, None cancels.

    After an import there is nothing to cancel, so the choice is only Add or Skip.
    """
    actionable = bool(plan.download or plan.update or plan.enable) and not plan.problems
    lines = dependency_lines(plan, display_name)
    box = QMessageBox(QMessageBox.Icon.Question, "Check Dependencies", "", QMessageBox.StandardButton.NoButton, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    text = name + "\n\n" + "\n".join(lines[:12])
    if len(lines) > 12:
        text += "\n… See Details for the full list."
        box.setDetailedText("\n".join(lines))
    box.setText(text)
    if plan.problems:
        box.setInformativeText("After making changes, run Tools → Check Dependencies again.")
    elif plan.fetch:
        box.setInformativeText("Download to the library for inspection? Review again before changing the pack.")
    elif plan.missing:
        box.setInformativeText("Missing requirements must be supplied manually.")
    if imported and not actionable:
        box.setDefaultButton(box.addButton("Close", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return False
    label = "Download and inspect" if plan.fetch else "Apply changes"
    add = box.addButton(label, QMessageBox.ButtonRole.AcceptRole) if actionable else None
    skip = box.addButton("Keep as is" if imported else "Continue without changes", QMessageBox.ButtonRole.NoRole)
    cancel = None if imported else box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    if add and plan.deferred and not plan.fetch:
        consent = QCheckBox("Allow the listed paused or skipped updates this time", box)
        box.setCheckBox(consent)
        add.setEnabled(False)
        consent.toggled.connect(add.setEnabled)
    box.setDefaultButton(cancel or skip)
    box.setEscapeButton(cancel or skip)
    box.exec()
    if add and box.clickedButton() is add:
        return True
    if imported or box.clickedButton() is skip:
        return False
    return None
