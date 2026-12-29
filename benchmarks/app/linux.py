"""A small form in a window of its own. It writes what was really saved to a file, so no model has to be believed."""

import json
import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

FIELDS = ("Title", "Person", "Place", "Note")
saved: list[dict] = []
GLib.set_prgname("JarvisBench")
window = Gtk.Window(title="JarvisBench")
window.set_default_size(520, 460)
window.connect("destroy", Gtk.main_quit)
grid = Gtk.Grid(margin=16, row_spacing=10, column_spacing=10)
window.add(grid)
entries = {}
for row, name in enumerate(FIELDS):
    label, entry = Gtk.Label(label=name, xalign=0), Gtk.Entry(hexpand=True)
    entry.get_accessible().set_name(name)
    grid.attach(label, 0, row, 1, 1)
    grid.attach(entry, 1, row, 1, 1)
    entries[name] = entry
urgent = Gtk.CheckButton(label="Urgent")
grid.attach(urgent, 1, 4, 1, 1)
button, status = Gtk.Button(label="Save entry"), Gtk.Label(label="Nothing saved yet", xalign=0)
grid.attach(button, 1, 5, 1, 1)
grid.attach(status, 0, 6, 2, 1)


def save(_):
    saved.append(
        {name: entry.get_text() for name, entry in entries.items()} | {"Urgent": urgent.get_active()}
    )
    with open(sys.argv[1], "w", encoding="utf-8") as file:
        json.dump(saved, file)
    for entry in entries.values():
        entry.set_text("")
    urgent.set_active(False)
    status.set_text(f"Saved {len(saved)}")
    entries["Title"].grab_focus()


button.connect("clicked", save)
window.show_all()
entries["Title"].grab_focus()
Gtk.main()
