"""A tiny shopping list app for the /live demo video (Tk, runs under X11 or Xwayland).

The entry box is pure white and the Add button a fixed green, so the
scripted demo model can find them in the screenshot by colour.
Every item added is written to --log, so the demo can check the result.
"""

import argparse
import json
import time
import tkinter as tk

ADD_GREEN = "#16a34a"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    args = parser.parse_args()

    root = tk.Tk()
    root.title("Shopping list")
    root.configure(bg="#f1f5f9")
    tk.Label(root, text="Shopping list", font=("DejaVu Sans", 24, "bold"), bg="#f1f5f9", fg="#0f172a").pack(anchor="w", padx=24, pady=(24, 12))
    row = tk.Frame(root, bg="#f1f5f9")
    row.pack(fill="x", padx=24)
    entry = tk.Entry(row, font=("DejaVu Sans", 18), bg="#ffffff", fg="#0f172a", relief="flat", highlightthickness=0, insertbackground="#0f172a")
    entry.pack(side="left", fill="x", expand=True, ipady=10)
    items = tk.Listbox(root, font=("DejaVu Sans", 18), bg="#f1f5f9", fg="#0f172a", relief="flat", highlightthickness=0, activestyle="none", selectbackground="#f1f5f9", selectforeground="#0f172a")

    def add():
        text = entry.get().strip()
        if text:
            items.insert("end", "  •  " + text)
            entry.delete(0, "end")
            with open(args.log, "a") as log:
                log.write(json.dumps({"added": text, "t": time.time()}) + "\n")

    tk.Button(row, text="Add", command=add, font=("DejaVu Sans", 16, "bold"), bg=ADD_GREEN, fg="white", activebackground=ADD_GREEN,
              activeforeground="white", relief="flat", bd=0, highlightthickness=0, padx=26, pady=8).pack(side="left", padx=(12, 0))
    items.pack(fill="both", expand=True, padx=24, pady=16)
    root.mainloop()


if __name__ == "__main__":
    main()
