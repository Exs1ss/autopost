"""Копирование и вставка в полях ввода при любой раскладке клавиатуры.

В Tkinter на Windows Ctrl+V / Ctrl+C / Ctrl+X / Ctrl+A не работают, когда включена
русская раскладка: Tk видит букву «м», а не «v». Здесь сочетания распознаются по коду
физической клавиши, а в каждое поле добавляется меню по правому клику.
"""
from __future__ import annotations

import tkinter as tk

# Windows virtual-key codes физических клавиш A, C, V, X
_VK = {65: "select_all", 67: "<<Copy>>", 86: "<<Paste>>", 88: "<<Cut>>"}
# Латинские keysym: эти сочетания Tk обрабатывает сам, их не дублируем
_LATIN = {"a", "c", "v", "x", "A", "C", "V", "X"}
_CLASSES = ("TEntry", "Entry", "Text", "TCombobox", "TSpinbox")


def _select_all(w: tk.Widget) -> None:
    if isinstance(w, tk.Text):
        w.tag_add("sel", "1.0", "end-1c")
        w.mark_set("insert", "end-1c")
    else:
        w.select_range(0, "end")
        w.icursor("end")


def _on_ctrl_key(event: tk.Event):
    if event.keysym in _LATIN:
        return None
    action = _VK.get(event.keycode)
    if not action:
        return None
    if action == "select_all":
        _select_all(event.widget)
    else:
        event.widget.event_generate(action)
    return "break"


def _on_right_click(event: tk.Event):
    w = event.widget
    try:
        w.focus_set()
    except tk.TclError:
        pass
    menu = tk.Menu(w, tearoff=0)
    menu.add_command(label="Вставить", command=lambda: w.event_generate("<<Paste>>"))
    menu.add_command(label="Копировать", command=lambda: w.event_generate("<<Copy>>"))
    menu.add_command(label="Вырезать", command=lambda: w.event_generate("<<Cut>>"))
    menu.add_separator()
    menu.add_command(label="Выделить всё", command=lambda: _select_all(w))
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def install(root: tk.Misc) -> None:
    for cls in _CLASSES:
        root.bind_class(cls, "<Control-KeyPress>", _on_ctrl_key, add="+")
        root.bind_class(cls, "<Button-3>", _on_right_click, add="+")
