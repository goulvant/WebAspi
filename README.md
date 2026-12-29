<p align="center">
  <img src="assets/webaspi_logo.png" width="140" alt="WebAspi logo" /><br/>
  <img src="assets/webaspi_title.png" width="380" alt="WEB-ASPI" />
</p>

<p align="center"><b>Pointe une vidéo dans ton navigateur, choisis la qualité, télécharge.</b><br/>
Logiciel Windows + extension Chrome / Edge.</p>

> **Limite respectée** : WebAspi traite uniquement les flux vidéo **non protégés par DRM**. Les contenus protégés (Widevine, FairPlay, PlayReady) sont signalés et jamais contournés. N'utilise WebAspi que pour des contenus que tu as le droit de télécharger.

## Fonctionnalités

- **Sélecteur visuel** : aperçu de ton onglet avec zones cliquables (lecteurs, vignettes, playlists) + clic libre n'importe où.
- **Universel** : YouTube, Facebook, Instagram, TikTok, Dailymotion, Vimeo, X, Reddit, sites spécialisés et sites génériques (via `yt-dlp` + flux réseau interceptés).
- **Multi-profils** Chrome / Edge ouverts simultanément (cookies isolés par profil).
- **Préréglages** (intégrés + personnalisés) avec préréglage par défaut.
- **Menu clic droit Chrome** : « Télécharger avec WebAspi » ou « Choisir la qualité… ».
- **Formats** MP4 / MKV / M4A / MP3, qualités vidéo et audio (kbps), sous-titres intégrés ou `.srt`.
- **Découpage** d'extrait `Début → Fin` (`HH:MM:SS`), **pochette d'album & métadonnées**, **limite de bande passante**.
- **Boutons de défilement** (⤒ ▲ ▼) pour parcourir la page depuis WebAspi.
- **Sélecteur de dossier** assorti au thème sombre, file d'attente, historique, notifications.
- **Confidentialité** : captures et cookies 100 % en RAM, **Mode discret**, bouton « Tout effacer ».
- **Logo animé en téléchargement** : vortex animé dans l'interface, la barre des tâches Windows et le System Tray dès qu'un téléchargement est actif.

## Installation (Windows — recommandée)

Prérequis : Windows 10/11 (aucune installation de Python, FFmpeg ou Deno nécessaire).

1. Télécharge et lance **`WebAspi-Setup-1.0.1.exe`**.
   - **Note Windows SmartScreen** : le logiciel n'ayant pas de certificat de signature payant, Windows peut afficher « Windows a protégé votre ordinateur ». Clique sur **Informations complémentaires** → **Exécuter quand même**.
   - L'installation se fait dans ton profil utilisateur (`%LOCALAPPDATA%\Programs\WebAspi`) : **aucun droit administrateur n'est requis**.
2. Lance **WebAspi** depuis le raccourci Bureau ou le Menu Démarrer.
3. Installe l'extension Chrome / Edge en suivant l'étape ci-dessous (via le bouton **Ouvrir le dossier extension** dans l'onglet **Extension** de WebAspi).

## Installation (depuis les sources)

Prérequis : Windows 10/11, Python 3.12.

```powershell
git clone https://github.com/goulvant/WebAspi.git
cd WebAspi
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\launch_webaspi.bat
```

## Installer et appairer l'extension Chrome / Edge

1. Ouvre `chrome://extensions` (ou `edge://extensions`) et active le **Mode développeur**.
2. **Charger l'extension non empaquetée** → sélectionne le dossier `extension/` (bouton **Ouvrir le dossier extension** dans WebAspi).
3. Dans WebAspi → onglet **Extension** → **Copier** le jeton d'appairage.
4. Clique sur l'icône de l'extension, colle le jeton, **Connecter** (à répéter dans chaque profil Chrome).

## Utilisation

1. Ouvre une vidéo ou une page de vidéos dans Chrome/Edge.
2. Reviens sur WebAspi : clique sur une zone surlignée (ou fais un clic libre).
3. Choisis format, qualité, extrait éventuel, puis lance le téléchargement.

## Développement

```powershell
.\.venv\Scripts\python.exe scripts\pre_release_audit.py   # audit + tests
.\.venv\Scripts\python.exe assets\generate_assets.py      # régénère les icônes
.\.venv\Scripts\python.exe build_exe.py                   # build .exe (PyInstaller)
```
