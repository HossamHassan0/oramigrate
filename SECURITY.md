# Security policy

oramigrate reads SQL files and, for `validate`, connects to databases with the
credentials you give it. It only runs `SELECT` statements during validation.

If you find a security problem (for example, a way to make `validate` run anything
other than a read-only query), please **do not open a public issue**. Use GitHub's
private vulnerability reporting ("Report a vulnerability" on the Security tab)
instead. You'll get a reply within a week.

Tip: pass passwords through `ORAMIGRATE_SOURCE_PASSWORD` / `ORAMIGRATE_TARGET_PASSWORD`
instead of in the URL, so they don't end up in shell history or CI logs.
