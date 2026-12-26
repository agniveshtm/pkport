import click
import questionary

HINT = (
    "↑/↓ · space mark · Enter kill · / filter · r refresh · a port · p paths · "
    "g group · f project · q quit"
)

LOGO = """██████╗ ██╗  ██╗██████╗  ██████╗ ██████╗ ████████╗
██╔══██╗██║ ██╔╝██╔══██╗██╔═══██╗██╔══██╗╚══██╔══╝
██████╔╝█████╔╝ ██████╔╝██║   ██║██████╔╝   ██║
██╔═══╝ ██╔═██╗ ██╔═══╝ ██║   ██║██╔══██╗   ██║
██║     ██║  ██╗██║     ╚██████╔╝██║  ██║   ██║
╚═╝     ╚═╝  ╚═╝╚═╝      ╚═════╝ ╚═╝  ╚═╝   ╚═╝"""

STYLE = questionary.Style(
    [
        ("qmark", "fg:ansigreen bold"),
        ("question", "bold"),
        ("instruction", "fg:ansibrightblack"),
        ("pointer", "fg:ansibrightcyan bold"),
        ("highlighted", "fg:white bold"),
        ("selected", "fg:ansigreen"),
        ("separator", "fg:ansibrightblack"),
        ("disabled", "fg:ansired"),
        # the search box above the rows: a bordered frame with a title, so it reads as an
        # input rather than as another line of the table
        ("frame", "fg:ansicyan"),
        ("frame.border", "fg:ansicyan"),
        ("frame.label", "fg:ansicyan bold"),
        ("searchbox", "fg:white bold"),
        ("searchbox-idle", "fg:ansibrightblack"),
        ("searchbox-active", "fg:ansicyan bold"),
        ("searchbox-miss", "fg:ansired bold"),
    ]
)


def print_banner(subtitle: str) -> None:
    for line in LOGO.splitlines():
        click.echo(click.style(line, fg="cyan", bold=True))
    click.echo()  # blank line after logo
    click.echo(click.style(subtitle, fg="bright_black"))
    click.echo()  # blank line after subtitle


def print_cancelled() -> None:
    click.clear()
    for line in LOGO.splitlines():
        click.echo(click.style(line, fg="yellow", bold=True))
    click.echo(click.style("Closed by user", fg="blue"))
