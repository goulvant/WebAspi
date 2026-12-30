# Suivi du projet WebAspi

> Dernière mise à jour : 2026-12-30. Fichier de reprise pour une nouvelle conversation.
> Dépôt public : https://github.com/goulvant/WebAspi (branche `main`, compte `goulvant`).
> Release v1.0.2 : https://github.com/goulvant/WebAspi/releases/tag/v1.0.2
> Dossier local : `C:\Projets\WebAspi`

## 1. Concept

Logiciel Windows (fenêtre PyWebView + serveur local FastAPI + icône System Tray) associé à une extension Chrome/Edge (Manifest V3).
Fonction phare : le **Sélecteur visuel**. WebAspi affiche une capture de l'onglet du navigateur avec des zones cliquables (lecteurs, vignettes, playlists). L'utilisateur pointe une vidéo, WebAspi propose les formats et qualités disponibles, puis télécharge.

**Limite stricte** : flux non protégés uniquement. Les contenus DRM (Widevine, PlayReady, FairPlay) sont détectés, signalés en français et **jamais contournés**.

## 2. Structure du logiciel

```
WebAspi/
├─ app.py                  Point d'entrée : py_overrides, mutex Windows, serveur uvicorn, System Tray, fenêtre PyWebView, icône Windows
├─ launch_webaspi.bat      Lanceur (pythonw, sans console)
├─ build_exe.py            Build PyInstaller (--onedir) + installateur Inno Setup (WebAspi-Setup-1.0.2.exe) + SHA256SUMS.txt
├─ installer/              webaspi.iss (Inno Setup 6, user-scope sans admin), version_info.txt, GUIDE_INSTALLATION.txt, GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf
├─ requirements.txt        Dépendances runtime (requests>=2.32.4, Pillow>=11.1.0, fastapi, uvicorn, yt-dlp, deno, pywebview...)
├─ requirements-dev.txt    Dépendances de test, build et audit (pytest, httpx, pyinstaller, pip-audit, bandit)
├─ requirements.lock       Verrou exact avec empreintes SHA-256 pour builds reproductibles
├─ sbom.cdx.json           SBOM CycloneDX 1.5 (paquets Python + ffmpeg/ffprobe/deno)
├─ .github/workflows/      security-ci.yml (CI GitHub Actions SAST Bandit + pip-audit + pytest, actions épinglées par SHA)
├─ suivi.md                Ce fichier
├─ backend/
│  ├─ config.py            Chemins, %APPDATA%\WebAspi, réglages par défaut, détection ffmpeg (ajoute son dossier au PATH) et deno
│  ├─ security.py          Auth mutuelle HMAC-SHA256 extension, session UI HttpOnly+CSRF, ticket unique, rate limiting
│  ├─ net_safety.py        Validation anti-SSRF (IPs publiques, DNS, redirections, garde yt-dlp urlopen)
│  ├─ ephemeral.py         Stockage 100 % RAM : captures, flux, cookies (clé (client_id, tab_id)), téléchargements en mode discret
│  ├─ storage.py           SQLite %APPDATA%\WebAspi\webaspi.db (schéma v2, migrations ALTER TABLE, PRAGMA secure_delete=ON)
│  ├─ ws_hub.py            WebSockets : UI + extensions multi-profils, anti-hijack client_id, révocation sur rotation
│  ├─ detector.py          Résolution en cascade : yt-dlp -> flux réseau interceptés -> media_src HTML5 -> scan HTML. Détection DRM
│  ├─ downloader.py        File d'attente concurrente, staging isolé outtmpl littéral, découpage, métadonnées, noms Windows sûrs
│  ├─ icon_animator.py     Animation barre des tâches Windows (HICON/WM_SETICON) et System Tray (pystray) pendant les téléchargements
│  ├─ presets.py           5 préréglages intégrés + préréglages personnalisés + préréglage par défaut
│  ├─ fs_browser.py        Navigation sûre dans les dossiers (anti-UNC, anti-%APPDATA%\WebAspi, anti-dossiers système)
│  ├─ py_overrides.py      MetaPathFinder stdlib pour charger des wheels yt-dlp / yt-dlp-ejs mises à jour en mode compilé
│  ├─ updater.py           Vérification / mise à jour de yt-dlp (HTTPS allowlist, SHA-256, anti-downgrade, quotas zip-bomb)
│  ├─ tray.py              Icône System Tray (pystray) avec mise à jour dynamique d'image et de titre
│  └─ server.py            API REST (UI-only) + TrustedHost + CSP + no-store + /ws/ui + /ws/extension
├─ extension/              MV3 (v1.0.2) : manifest, background.js (HMAC mutuel + cookies stricts), content.js, popup.*, icons/
├─ ui/                     index.html, styles.css, app.js, assets/ (logo.png, logo_anim.webp, title.png)
├─ assets/                 generate_assets.py, webaspi.ico, webaspi_logo/title/tray.png, webaspi_anim.webp, source/
├─ scripts/                pre_release_audit.py (SAST Bandit, pip-audit, hygiène, pytest), generate_lock_and_sbom.py
└─ tests/                  13 fichiers (dont test_security_audit_regressions.py couvrant WA-01 à WA-14)
```

Ports et chemins utiles : API sur `127.0.0.1:47891`. Données utilisateur dans `%APPDATA%\WebAspi\` (base SQLite et `pairing_token.txt`). Téléchargements dans `Téléchargements\WebAspi` par défaut.

## 3. Ce qui a été construit (par plan)

| Plan | Contenu | État |
|---|---|---|
| Cahier des charges + plan initial | Sélecteur visuel, extension MV3, appairage par jeton, RAM, mode discret, System Tray, lanceur `.bat`, build `.exe` | Fait |
| Facebook / Instagram | Reels, Watch, posts, stories, carrousels mixtes photos/vidéos (`playlist_item` exact), liens courts | Fait |
| Multi-profils Chrome | Plusieurs profils Chrome/Edge simultanés, cookies isolés par `(client_id, tab_id)`, option « Onglet actif », nom de profil | Fait |
| Mode universel | Toutes plateformes (mainstream et spécialisées) et sites génériques, sniffer HLS/DASH/MP4, cascade à 4 niveaux | Fait |
| Dossier + miniatures | Sélecteur de dossier sombre, fin des rectangles vides (préparation des images avant capture, miniature de secours) | Fait |
| Release v1.0 | Préréglages, pochette et métadonnées, découpage `HH:MM:SS`, limite de débit, clic droit Chrome, boutons de défilement ⤒ ▲ ▼ | Fait, 40 tests OK |
| Branding | Logo + titre néon `WEB-ASPI` : `.ico`, tray, UI, extension, barre des tâches | Fait |
| GitHub | Dépôt public `goulvant/WebAspi` créé et poussé | Fait |
| Compilation & Release v1.0.0 | Bundle PyInstaller `--onedir`, `py_overrides` (SHA-256), installateur Inno Setup `WebAspi-Setup-1.0.0.exe` (104,2 Mo, sans admin), guide PDF 1 page A4, commit `45cde59`, tag & Release publique `v1.0.0` | Fait, 45 tests OK |
| Release v1.0.1 (logo animé) | Animation du logo depuis `logo_animation_master.mp4` (`logo_anim.webp` 473,1 Ko UI + `webaspi_anim.webp` 93,8 Ko desktop), `backend/icon_animator.py` (barre des tâches Windows `HICON`/`WM_SETICON` + System Tray `pystray`), listener d'activité backend, installateur `WebAspi-Setup-1.0.1.exe` (104,7 Mo) | Fait, 49 tests OK |
| Release v1.0.2 (durcissement DSH) | Remédiation complète de l'audit DSH (`WA-01` à `WA-15`) : HMAC mutuel extension, staging `outtmpl` anti-fuite de cookies, anti-SSRF, moindre privilège UI/extension, cookie `HttpOnly`+CSRF, TrustedHost+CSP+`no-store`, updater `yt-dlp` borné, `requirements.lock` SHA-256 + SBOM CycloneDX + CI SAST Bandit/`pip-audit`, réécriture propre de l'historique Git | Fait |

Correctifs notables en cours de route (à connaître) :
- Sous `pythonw.exe`, `sys.stdout`/`stderr` valent `None` : géré par `_ensure_stdio()` et `log_config=None`.
- YouTube exige `deno` + `yt-dlp-ejs`. Sans eux : erreur 403 sur l'audio.
- Les cookies sont envoyés à `yt-dlp` via `io.StringIO` (jamais sur disque), avec retry sans cookies si échec.
- Le découpage partiel exige que `ffmpeg` soit dans le `PATH` (corrigé dans `config.py`).
- MV3 : `FileReader` n'existe pas dans le service worker (utiliser `Uint8Array` + `btoa`).
- Les migrations SQLite ne doivent **jamais** supprimer l'historique : garder `SCHEMA_VERSION = 2` et utiliser `ALTER TABLE`.

## 4. Fonctionnalités v1.0 (résumé)

Sélecteur visuel et clic libre · sélection multiple (`Ctrl+Clic`) · formats MP4, MKV, M4A, MP3 · qualités vidéo et audio (kbps) · sous-titres intégrés ou `.srt` · playlists et carrousels · préréglages (CRUD + défaut) · clic droit Chrome (« Télécharger avec WebAspi » / « Choisir la qualité… », qui ramène la fenêtre au premier plan) · découpage `Début → Fin` · pochette et métadonnées · limite de débit en Mo/s (0 = illimité) · classement par site · numérotation anti-doublon `Titre (1)` · mode discret · « Tout effacer » · notifications et badge d'erreurs.

## 5. Décisions de l'utilisateur

- Périmètre : flux non-DRM uniquement.
- Plateformes : YouTube, xHamster, Facebook, Instagram, puis **toutes** les plateformes et tous les sites avec vidéo.
- Multi-profils : l'utilisateur utilise deux profils Chrome en même temps, les deux doivent fonctionner.
- Nouvelles fonctions **acceptées** : pochette et métadonnées (case à cocher), découpage avec « Vidéo complète / Vidéo partielle », limite de débit dans les réglages généraux, menu clic droit Chrome, préréglages (défaut + prêts à l'emploi + personnalisés), boutons de défilement dans le sélecteur visuel.
- **Refusées** : SponsorBlock, mode « 1-clic » du sélecteur visuel.
- Interface : thème sombre, sélecteur de dossier assorti au logiciel, vignettes toujours illustrées.
- Logo : version retravaillée sur Google Flow (squircle de verre, vortex or/violet, triangle cyan) + titre néon `WEB-ASPI`. Validé, rendu « parfait ». Masters dans `assets/source/`.
- Dépôt GitHub **public**, sous le compte `goulvant`. Objectif : proposer le logiciel à des amis.
- Méthode de travail : l'utilisateur veut `/plan` puis son approbation avant tout code. Réponses en français, concises.

## 6. État de la compilation v1.0.2 & points restants

- **Installateur & artefacts** : **`dist/WebAspi-Setup-1.0.2.exe`** (Inno Setup 6.7.3, `PrivilegesRequired=lowest`, installation dans `%LOCALAPPDATA%\Programs\WebAspi`, **sans droits admin**), accompagné de `sbom.cdx.json` (CycloneDX 1.5), `GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf` et `SHA256SUMS.txt`.
- **Sécurité & Supply Chain (`v1.0.2`)** :
  - `WA-01` à `WA-15` corrigés et couverts par `tests/test_security_audit_regressions.py`.
  - Dépendances verrouillées avec empreintes SHA-256 dans `requirements.lock` (`pip install --require-hashes --only-binary=:all: -r requirements.lock`).
  - Workflow CI GitHub Actions `.github/workflows/security-ci.yml` (actions épinglées par SHA, `node --check`, Bandit SAST, `pip-audit`, `pytest`).
  - Historique Git public nettoyé de toute référence personnelle (chemins locaux + email noreply GitHub).
- **GitHub & Release** : Release publique `v1.0.2` sur https://github.com/goulvant/WebAspi/releases/tag/v1.0.2.

Points encore ouverts (optionnels) :
- Après mise à jour vers `v1.0.2`, cliquer une fois sur **Actualiser (⟳)** dans `chrome://extensions` pour activer le handshake HMAC mutuel.
- Ajouter un fichier `LICENSE` (ex. MIT) si souhaité.
- Publication éventuelle sur le Chrome Web Store (compte développeur + politique de confidentialité).

## 7. Reprendre le projet

Commandes (PowerShell 5.1 : pas de `&&`, utiliser `;`) :

```powershell
cd C:\Projets\WebAspi
.\launch_webaspi.bat                                         # lancer l'appli
.\.venv\Scripts\python.exe scripts\pre_release_audit.py      # audit sécurité (Bandit + pip-audit + hygiène) + tests pytest
.\.venv\Scripts\python.exe assets\generate_assets.py         # régénère icônes, titres et WebP animés depuis assets/source
.\.venv\Scripts\python.exe scripts\generate_lock_and_sbom.py # régénère requirements.lock (SHA-256) et sbom.cdx.json
.\.venv\Scripts\python.exe build_exe.py                      # build PyInstaller --onedir + installateur WebAspi-Setup-1.0.2.exe + SHA256SUMS.txt
```

Toujours utiliser `.\.venv\Scripts\python.exe` (jamais `python` seul). Après modification de l'extension : recharger dans `chrome://extensions` pour **chaque** profil, puis relancer WebAspi (icône System Tray, **Quitter**).

Environnement : Python 3.12.10, `yt-dlp 2026.12.12`, `deno 2.9.10`, FFmpeg 8.0 (via `static-ffmpeg`), `pywebview 6.2`, `mutagen 1.48`.

Prochaines étapes suggérées :
1. Tester `WebAspi-Setup-1.0.0.exe` en réel sur un autre PC vierge (ou sur ce PC après avoir quitté l'instance dev sur le port `47891`).
2. Traiter les retours des amis si besoin (éventuelle `v1.0.1`).
3. Optionnel : ajouter un fichier `LICENSE` et commiter la mise à jour de `suivi.md`.
