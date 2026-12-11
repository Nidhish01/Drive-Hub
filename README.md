# DriveHub

One Windows app for all your Google accounts: storage left per account, combined free space,
"best account to store next", and a file browser (largest / recent / trash) that searches every Drive at once.

## Run
1. Double-click `run.bat` (first run installs dependencies, ~1 min). A desktop window opens.
2. Follow the on-screen one-time setup: create a free Google Cloud OAuth client (type **Desktop app**),
   add your Gmail addresses as **Test users**, drop the downloaded JSON into the window.
3. Click **+ Add Google account** for each account.

Optional: `build_exe.bat` → `dist\DriveHub.exe` single file to pin to Start/taskbar.

## What it shows
- Per account: total, used, free; split into Drive, Trash, and Photos + Gmail.
- Totals across accounts, reclaimable trash, warnings for accounts >90% full.
- Files: largest first (find space hogs), recent, trash; filter by type; search names across all accounts.

## Limits (set by Google, not this app)
- **Photos**: since March 2025 Google lets third-party apps see only photos the app itself uploaded.
  So Photos storage is shown combined with Gmail as "Photos + Gmail" (= total used − Drive). No per-photo listing.
- Read-only access (`drive.readonly`). The app never changes or deletes your files.
- In "Testing" mode Google may ask you to re-sign-in every 7 days. Publish the app in
  Google Auth Platform → Audience to stop that (still only you use it).

## Privacy
Everything runs on your PC. OAuth tokens + client secret live in `%USERPROFILE%\.drivehub`.
Remove an account in the app to revoke its token.
