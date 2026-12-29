# Suivi du projet WebAspi

> Dernière mise à jour : 2026-12-29. Fichier de reprise pour une nouvelle conversation.
> Dépôt public : https://github.com/goulvant/WebAspi (branche `main`, compte `goulvant`).
> Release v1.0.1 : https://github.com/goulvant/WebAspi/releases/tag/v1.0.1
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
├─ build_exe.py            Build PyInstaller (--onedir) + installateur Inno Setup (WebAspi-Setup-1.0.1.exe)
├─ installer/              webaspi.iss (Inno Setup 6, user-scope sans admin), version_info.txt, GUIDE_INSTALLATION.txt, GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf
├─ requirements.txt        fastapi, uvicorn, yt-dlp, yt-dlp-ejs, deno, mutagen, pywebview, static-ffmpeg, pystray, Pillow, pytest, httpx, pyinstaller...
├─ suivi.md                Ce fichier
├─ backend/
│  ├─ config.py            Chemins, %APPDATA%\WebAspi, réglages par défaut, détection ffmpeg (ajoute son dossier au PATH) et deno
│  ├─ security.py          Jeton d'appairage persistant (X-WebAspi-Token) + clé de session UI en RAM (X-WebAspi-UI-Key)
│  ├─ ephemeral.py         Stockage 100 % RAM : captures, flux, cookies (clé (client_id, tab_id)), téléchargements en mode discret
│  ├─ storage.py           SQLite %APPDATA%\WebAspi\webaspi.db (schéma v2, migrations ALTER TABLE non destructives)
│  ├─ ws_hub.py            WebSockets : UI + extensions multi-profils, RPC, routage de context_menu_action
│  ├─ detector.py          Résolution en cascade : yt-dlp -> flux réseau interceptés -> media_src HTML5 -> scan HTML. Détection DRM
│  ├─ downloader.py        File d'attente concurrente (1 à 6), découpage, pochette/métadonnées, limite de débit, noms uniques, listener d'activité
│  ├─ icon_animator.py     Animation barre des tâches Windows (HICON/WM_SETICON) et System Tray (pystray) pendant les téléchargements
│  ├─ presets.py           5 préréglages intégrés + préréglages personnalisés + préréglage par défaut
│  ├─ fs_browser.py        Navigation sûre dans les dossiers (sélecteur de dossier sombre)
│  ├─ py_overrides.py      MetaPathFinder stdlib pour charger des wheels yt-dlp / yt-dlp-ejs mises à jour en mode compilé
│  ├─ updater.py           Vérification / mise à jour de yt-dlp (wheels pur-Python + SHA-256 en mode .exe, pip en dev)
│  ├─ tray.py              Icône System Tray (pystray) avec mise à jour dynamique d'image et de titre
│  └─ server.py            API REST + /ws/ui + /ws/extension
├─ extension/              MV3 : manifest, background.js (service worker), content.js, popup.*, icons/
├─ ui/                     index.html, styles.css, app.js, assets/ (logo.png, logo_anim.webp, title.png)
├─ assets/                 generate_assets.py, webaspi.ico, webaspi_logo/title/tray.png, webaspi_anim.webp, source/ (masters .jpg + logo_animation_master.mp4)
├─ scripts/pre_release_audit.py   Audit complet (syntaxe, JSON, JS, dépendances, pytest)
└─ tests/                  12 fichiers, 49 tests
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

## 6. État de la compilation v1.0.1 & points restants

- **Compilateur & format validés (Option A)** : installateur unique **`dist/WebAspi-Setup-1.0.1.exe`** (Inno Setup 6.7.3, `PrivilegesRequired=lowest`, installation dans `%LOCALAPPDATA%\Programs\WebAspi`, **sans droits admin**, raccourcis Bureau/Menu Démarrer, mutex `Local\WebAspiDesktopMutex`, désinstalleur propre).
- **Bundle embarqué** : PyInstaller `--onedir` (**340,6 Mo** décompressés dont `static-ffmpeg` 189,1 Mo + `deno` 96,5 Mo, compressé en **104,7 Mo** par LZMA2, soit +0,5 Mo pour les 2 WebP animés). Inclut `yt_dlp_ejs` (solveurs JS), `webview`, `assets/` finaux (sans `assets/source/`), `webaspi_anim.webp`, `ui/assets/logo_anim.webp`, `extension/` et `GUIDE_INSTALLATION.txt`.
- **Mise à jour `yt-dlp` en mode `.exe`** : opérationnelle via `backend/py_overrides.py` (`MetaPathFinder` stdlib inséré avant `PyiFrozenImporter` dans `sys.meta_path`) + `backend/updater.py` (wheels pur-Python `yt-dlp` et `yt-dlp-ejs` vérifiées SHA-256, protection anti *path traversal*, remplacement atomique dans `%APPDATA%\WebAspi\py_overrides\`).
- **Guide d'installation PDF** : `GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf` (1 page A4, thème sombre néon `WEB-ASPI`, généré via Edge headless, présent dans `installer/`).
- **Tests & validation** :
  - `scripts/pre_release_audit.py` : **49/49 tests pytest OK** (inclut `tests/test_icon_animation.py`, `tests/test_packaging_and_overrides.py` et le vrai téléchargement YouTube découpé MP3 + pochette).
  - Test réel de `dist\WebAspi\WebAspi.exe --headless` avec `PATH` nettoyé (`C:\Windows\System32;C:\Windows`, sans `.venv`) : `/api/health` (`1.0.1`), `/api/bootstrap` (`ffmpeg` embarqué + `yt-dlp 2026.12.12`).
- **GitHub & Release** : Release publique `v1.0.1` sur https://github.com/goulvant/WebAspi/releases/tag/v1.0.1 avec `WebAspi-Setup-1.0.1.exe` et `GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf`.

Points encore ouverts (optionnels) :
- Test utilisateur final de l'installateur `WebAspi-Setup-1.0.1.exe` en conditions réelles (SmartScreen, WebView2, extension Chrome/Edge, animation visuelle pendant un vrai téléchargement).
- Ajouter un fichier `LICENSE` (ex. MIT) si souhaité.
- Publication éventuelle sur le Chrome Web Store (compte développeur + politique de confidentialité).

## 7. Reprendre le projet

Commandes (PowerShell 5.1 : pas de `&&`, utiliser `;`) :

```powershell
cd C:\Projets\WebAspi
.\launch_webaspi.bat                                         # lancer l'appli
.\.venv\Scripts\python.exe scripts\pre_release_audit.py      # audit + 49 tests (dont un vrai téléchargement YouTube de 6 s)
.\.venv\Scripts\python.exe assets\generate_assets.py         # régénère icônes, titres et WebP animés depuis assets/source
.\.venv\Scripts\python.exe build_exe.py                      # build PyInstaller --onedir + installateur Inno Setup WebAspi-Setup-1.0.1.exe
```

Toujours utiliser `.\.venv\Scripts\python.exe` (jamais `python` seul). Après modification de l'extension : recharger dans `chrome://extensions` pour **chaque** profil, puis relancer WebAspi (icône System Tray, **Quitter**).

Environnement : Python 3.12.10, `yt-dlp 2026.12.12`, `deno 2.9.10`, FFmpeg 8.0 (via `static-ffmpeg`), `pywebview 6.2`, `mutagen 1.48`.

Prochaines étapes suggérées :
1. Tester `WebAspi-Setup-1.0.0.exe` en réel sur un autre PC vierge (ou sur ce PC après avoir quitté l'instance dev sur le port `47891`).
2. Traiter les retours des amis si besoin (éventuelle `v1.0.1`).
3. Optionnel : ajouter un fichier `LICENSE` et commiter la mise à jour de `suivi.md`.
