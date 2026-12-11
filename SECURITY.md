# Security policy

localclean runs only on your own Mac. It sends nothing anywhere, and it moves files to the Trash
rather than deleting them. Security problems still matter: it reads file and app names, runs
system commands, and can ask for your password to remove system items.

## Reporting a problem

Please **don't open a public issue** for a security problem. Instead, report it privately:
on GitHub, go to the repository's **Security** tab and choose **Report a vulnerability**.

Include what you found, how to reproduce it, and which version you ran (`localclean --version`).
I'll reply within 7 days, and credit you in the changelog if you'd like.

## Supported versions

Only the latest release gets security fixes.

## What counts

Examples of what I'd like to hear about:

- A file name, app name or other outside data that makes localclean run a command or script.
- A way to make localclean move, change or reveal files outside what it says it will touch.
- A way around the dry run, the Trash, or the password prompt.
- Anything that sends data off the machine.
