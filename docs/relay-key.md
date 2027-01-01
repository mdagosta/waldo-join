# Rotating the relay's GitHub App key

The relay commits records to the runs repo as the `waldo-join` GitHub App, signing in with the
App's private key (`relay.py --key`, `~/.config/waldo-join/relay/spike.pem` by default, apart from
the models and logs in waldo-join's home). Whoever holds that key can write every repository the
App is installed on, as the App (the relay asks only for the runs repo's), so it lives only on the
machine that runs the relay, with a backup in 1Password. Rotate it before the relay goes public, and whenever it may have leaked.

GitHub lets an App have several keys at once, so the relay keeps running while you swap them.

1. **Make a new key.** On GitHub: Settings, Developer settings, GitHub Apps, `waldo-join`, Edit.
   Under "Private keys", "Generate a private key". The browser downloads
   `waldo-join.<date>.private-key.pem`. The same page shows the App ID, which `--app-id` takes.
2. **Back it up.** Add the `.pem` to 1Password as a document, named for the App and the date.
3. **Put it where the relay reads it**, readable only by the relay's user, with the old one kept
   beside it until the new one works (or `--key` names wherever yours is). The first time, make
   its folder with `mkdir -p -m 700 ~/.config/waldo-join/relay` and skip the `mv`:
   ```
   mv ~/.config/waldo-join/relay/spike.pem ~/.config/waldo-join/relay/spike.pem.old
   install -m 600 ~/Downloads/waldo-join.<date>.private-key.pem ~/.config/waldo-join/relay/spike.pem
   ```
   Then delete the download.
4. **Restart the relay** with the same command line as before: its `--app-id`, `--installation`
   and every other flag it runs with (`--public-url`, `--state`, `--port`, `--url`). Started
   without them, it tells joiners a localhost address and starts from an empty queue. It asks GitHub
   for an installation token as it starts, so a bad key stops it there:
   - no file at the path: `FileNotFoundError`;
   - a file that isn't a private key: an error from PyJWT, before it reaches GitHub;
   - a key GitHub doesn't know, or the wrong `--app-id`: `installation token: HTTP 401`;
   - the wrong `--installation` (its settings page has the number in its URL,
     `.../settings/installations/<number>`): `installation token: HTTP 404`.

   To go back, move `spike.pem.old` back. Once it's up, the next record a joiner pushes shows in
   `relay.log` as `committed 1 record(s): ...` within a minute.
5. **Delete the old key** on the same GitHub page, once the relay commits with the new one. Then
   delete `spike.pem.old`, and archive the old key's 1Password item if it has one.

Records the relay accepted before it stopped aren't lost in the restart: they wait in
`<state>/queue.sqlite`, and it commits them when it's up again.
