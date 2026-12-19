"""Application entry point for the Tkinter control panel."""

from ui.control_panel import ControlPanelApp


def main():
    app = ControlPanelApp()
    app.mainloop()


if __name__ == "__main__":
    main()
