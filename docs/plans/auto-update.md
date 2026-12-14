# Mise à jour automatique : proposition

Deux chemins, selon la forme de l'app.

## 1. Install en une ligne (option A, choisie) : pas de Gatekeeper du tout

- Ce qui est installé : un dossier `~/.atelier` (scripts Python + page web), lancé par launchd avec
  `/usr/bin/python3` (signé par Apple). Le « app » du Dock est une web app Safari : elle affiche la page
  servie par le board, donc elle se met à jour avec le board, rien à remplacer.
- Fichiers récupérés par `curl` ou `git` : pas d'attribut `com.apple.quarantine`, Gatekeeper ne les regarde
  jamais. **Ni Developer ID, ni notarisation nécessaires.**
- Mise à jour : le dispatcher (déjà en marche toutes les 5 s) regarde une fois par heure la dernière release
  du dépôt public (`GET https://api.github.com/repos/<owner>/atelier/releases/latest`). Si elle est plus
  récente que `VERSION` : télécharge l'archive, vérifie son SHA-256 (fichier `SHA256SUMS` de la release, et
  idéalement une signature Ed25519 vérifiée avec une clé publique livrée dans l'install), remplace le dossier
  de façon atomique (nouveau dossier + `mv`), redémarre les jobs launchd. L'ancien dossier reste pour revenir
  en arrière.
- Réglage sur le board : « Mises à jour auto » on/off, et le numéro de version de chaque Mac (déjà affiché).
- Compatibilité : MAJOR différent = pas de mise à jour auto, une alerte sur le board (règle du CHANGELOG).
- Coût : ~1 jour. Release = tag + archive + SHA256SUMS (+ signature) poussés sur le dépôt public, scriptable.

## 2. Vraie app Mac pywebview (option C, DMG comme Cadence)

### Sparkle (recommandé si on fait l'app)
- Sparkle est un framework natif ; une app pywebview le charge via PyObjC
  (`objc.loadBundle` sur `Contents/Frameworks/Sparkle.framework`, puis `SPUStandardUpdaterController`).
  On garde tout : appcast signé EdDSA, UI « Nouvelle version », installation à la fermeture, canal rc.
- Même pipeline que Smalt : `generate_appcast`, appcast publié avec la release. Nouvelle clé EdDSA pour Atelier.

### Vérification maison des releases GitHub
- Faisable (API releases + téléchargement + remplacement du .app + relance), mais il faut refaire ce que
  Sparkle fait déjà : remplacer une app en cours d'exécution, droits sur /Applications, App Translocation,
  vérifier la signature de code de la nouvelle version avant de l'installer, rollback. Plus de risques, peu de gain.

### Signature et notarisation (obligatoires pour l'app)
- Certificat **Developer ID Application** : déjà là (celui de Smalt, même équipe).
- Signer **de l'intérieur vers l'extérieur** tout le bundle PyInstaller (chaque `.so`, `.dylib`,
  `Python.framework`, Sparkle et ses helpers), avec **hardened runtime** (`--options runtime`) et `--timestamp`.
- Entitlements pour Python embarqué : en général `com.apple.security.cs.allow-unsigned-executable-memory`
  (ctypes/libffi) et parfois `disable-library-validation` ; à confirmer au premier essai de notarisation.
- **Notariser** chaque DMG (`notarytool submit --wait`, la clé App Store Connect de Smalt suffit) puis `stapler staple`.
- Sans ça : le premier téléchargement depuis la landing page est bloqué par Gatekeeper, et Sparkle refuse
  une mise à jour dont la signature ne correspond pas à l'app installée.
- DMG par architecture (arm64, x86_64) ou un universal2 ; PyInstaller ne fait de l'universal2 qu'avec un Python universal2.
- CI : sur un runner macOS (trousseau CI, profil notary).
- Coût : 3 à 5 jours (bundle, signature, notarisation qui casse souvent au début, Sparkle via PyObjC, CI).

## Recommandation
Rester sur A et ajouter la mise à jour maison décrite en 1 : c'est sûr sans signature parce que rien
n'est jamais en quarantaine. Faire C + Sparkle seulement le jour où il faut une vraie app pour des gens qui
ne veulent pas de Terminal.
