# kamome

**Vos mangas, prêts à lire sur Kindle ou Kobo.** Cherchez un titre, cochez des chapitres ou des tomes entiers : kamome les télécharge, les assemble, les convertit à la taille exacte de votre liseuse et vous les envoie, par e-mail (Kindle), par Dropbox (Kobo) ou en téléchargement pour une copie par câble USB.

[English](README.md)

kamome est une petite appli web auto-hébergée : elle tourne chez vous dans Docker, et vous l'utilisez depuis votre navigateur, sur ordinateur ou téléphone. En coulisses :

- [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server) cherche et télécharge les chapitres ;
- [MangaDex](https://mangadex.org) sert uniquement à savoir quels chapitres forment quel tome ;
- [Kindle Comic Converter (KCC)](https://github.com/ciromattia/kcc) convertit les pages pour votre modèle de liseuse ;
- [calibre](https://calibre-ebook.com) produit le fichier Kindle (AZW3) pour la copie par câble, avec les vrais numéros de page.

> **kamome ne fournit, ne nomme et ne recommande aucune source ni aucun dépôt d'extensions.** C'est vous qui indiquez votre dépôt d'extensions pendant la configuration. Ce que vous téléchargez, et d'où, relève de votre responsabilité : respectez le droit d'auteur et les conditions des sources que vous utilisez.

## Sommaire

- [Ce que fait kamome](#ce-que-fait-kamome)
- [Avant de commencer](#avant-de-commencer)
- [Installation](#installation)
- [Configuration pas à pas](#configuration-pas-à-pas)
- [Utilisation au quotidien](#utilisation-au-quotidien)
- [Mettre les livres sur la liseuse](#mettre-les-livres-sur-la-liseuse)
- [Installer kamome sur un serveur](#installer-kamome-sur-un-serveur)
- [Entretien](#entretien)
- [Dépannage](#dépannage)
- [Développement](#développement)

## Ce que fait kamome

- **Recherche en texte libre**, en français ou en anglais : `titre tome 3`, `titre t1-3`, `titre ch 120-124`, `titre dernier chapitre`. Toutes vos sources sont interrogées en même temps, et les plus fournies remontent en tête.
- **Des tomes complets** : kamome regroupe les chapitres par tome grâce à MangaDex, signale les tomes incomplets et liste les chapitres manquants.
- **La bonne taille d'écran** : un profil KCC par modèle de Kindle (12 modèles) et de Kobo (15 modèles).
- **Livraison automatique** : par e-mail vers le Kindle, par Dropbox vers la Kobo. Un livre n'est jamais envoyé deux fois par erreur, et les échecs sont retentés.
- **Abonnements** : suivez une série, chaque nouveau chapitre arrive tout seul.
- **Suivi des tâches** : file persistante (elle reprend après un redémarrage), journal lisible, annulation et relance.
- **Historique** : vos dernières recherches et les mangas ouverts récemment, à portée de clic.
- **Sécurité** : connexion par passkey, sans mot de passe ; mots de passe et jetons chiffrés au repos, jamais réaffichés ni journalisés ; aucun port ouvert vers l'extérieur par défaut.
- Interface en français et en anglais, thème clair ou sombre, installable sur l'écran d'accueil du téléphone.

## Avant de commencer

Il vous faut :

- **Docker** : Docker Desktop sous Windows ou macOS, ou Docker Engine avec Compose v2 sous Linux.
- **Environ 3,5 Go de mémoire libre** pour l'ensemble (l'appli, Suwayomi et FlareSolverr), et quelques Go de disque pour les images Docker et vos livres.
- **L'URL d'un dépôt d'extensions** pour Suwayomi (le lien vers son fichier d'index, souvent `index.min.json`). kamome n'en fournit aucun.
- **Selon votre liseuse :**
  - *Kindle* : votre compte Amazon, et une boîte e-mail qui enverra les livres (un compte Gmail suffit) ;
  - *Kobo* : un câble USB et, pour l'envoi sans fil, un compte Dropbox (le gratuit suffit) et un modèle de Kobo qui propose Dropbox.

## Installation

1. **Récupérez le projet**
   ```bash
   git clone https://github.com/mchretien/kamome.git
   cd kamome
   ```
2. **Démarrez-le**
   ```bash
   docker compose up -d
   ```
   La première fois, Docker construit l'image puis Suwayomi s'initialise : comptez quelques minutes. Aucun fichier `.env` n'est nécessaire.
3. **Récupérez le code de configuration.** À son premier démarrage, kamome affiche dans ses journaux un code à usage unique, valable un temps limité :
   ```bash
   docker compose logs app | grep -B1 -A1 "Setup code"
   ```
   Code expiré ? `docker compose restart app` en génère un nouveau.
4. **Ouvrez http://localhost:8080/setup**, saisissez le code et créez votre **passkey** : votre navigateur vous propose d'utiliser l'empreinte, le visage, le code PIN de l'appareil ou votre gestionnaire de mots de passe. C'est ce qui vous connectera ensuite, sans mot de passe.

   kamome n'a qu'un seul utilisateur : vous. Vous pourrez ajouter d'autres passkeys (téléphone, autre ordinateur) dans *Réglages › Sécurité*.

L'assistant de configuration démarre ensuite tout seul.

## Configuration pas à pas

L'assistant compte quatre étapes. Tout reste modifiable plus tard dans *Réglages*, où chaque étape est aussi une page d'édition.

### 1. Liseuse

Choisissez **Kindle** ou **Kobo**, puis votre modèle exact : kamome prépare les pages à la résolution de cet écran. Une seule liseuse à la fois, mais vous pouvez en changer quand vous voulez ; les livres déjà préparés restent téléchargeables dans les deux formats.

**Avec un Kindle**, l'envoi se fait par e-mail (*Send to Kindle*). Deux réglages se font chez Amazon, une fois pour toutes :

1. Sur le site Amazon où votre Kindle est enregistré, ouvrez *Gérer votre contenu et vos appareils › Préférences › Paramètres des documents personnels*.
2. Dans *Paramètres de l'e-mail Envoyer vers Kindle*, copiez l'adresse de votre liseuse (elle se termine par `@kindle.com`) et collez-la dans kamome.
3. Plus bas, dans *Liste des e-mails approuvés pour les documents personnels*, ajoutez l'adresse qui enverra les livres (celle de l'étape suivante, par exemple votre adresse Gmail). **Sans cela, Amazon jette les e-mails sans prévenir.**
4. Choisissez votre modèle de Kindle dans kamome, puis *Enregistrer et continuer*.

**Avec une Kobo**, il suffit de choisir le modèle (il est indiqué dans *Paramètres › Informations sur l'appareil* de la Kobo). Les livres sont préparés au format Kobo (`.kepub.epub`), que la Kobo ouvre avec son lecteur le plus fluide.

> **Kobo : expérimental.** La prise en charge Kobo (format `.kepub.epub`, envoi par Dropbox) est testée automatiquement, mais pas encore sur une vraie liseuse. Vos retours sont les bienvenus dans les *issues*.

### 2. E-mail (Kindle)

kamome envoie les livres depuis votre propre boîte e-mail. Le plus simple est un compte Gmail avec un *mot de passe d'application* :

1. Activez la **validation en deux étapes** sur le compte Google (*Compte Google › Sécurité*). C'est obligatoire pour l'étape suivante.
2. Créez un **mot de passe d'application** sur [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords). Google affiche un code de 16 lettres.
3. Dans kamome, cliquez sur le bouton **Gmail** : serveur `smtp.gmail.com`, port `587` et sécurité STARTTLS sont remplis. Indiquez votre adresse Gmail complète comme identifiant et comme adresse d'envoi, et collez le code de 16 lettres comme mot de passe (avec ou sans les espaces).
4. Vérifiez que cette adresse Gmail figure bien dans la liste des e-mails approuvés d'Amazon (étape 1).
5. Cliquez sur **Tester l'envoi au Kindle** : un petit livre de test doit arriver sur la liseuse en quelques minutes.

Autre messagerie ? Renseignez simplement son serveur SMTP, son port et sa sécurité (en général STARTTLS sur le port 587, ou SSL sur le port 465).

Deux réglages facultatifs sur cette page :

- **Votre adresse personnelle** : elle reçoit le lien de connexion de secours, les alertes d'échec et, si vous l'activez, un avis à chaque livraison. Vide, ces messages partent vers l'adresse d'envoi.
- **Taille maximale des e-mails** (24 Mo par défaut) : un fichier plus lourd n'est pas envoyé par e-mail, il reste dans la Bibliothèque. Voir [Limites de taille](#limites-de-taille-kindle).

Avec une Kobo, cette étape est remplacée par la suivante. Elle reste disponible dans *Réglages › E-mail* pour les alertes et le lien de connexion de secours.

### 2. Dropbox (Kobo, facultatif)

La Kobo n'a pas d'adresse e-mail. En revanche, elle sait télécharger ce que vous déposez dans votre Dropbox : une fois Dropbox relié, chaque livre préparé part dans votre Dropbox, et la Kobo le récupère à sa prochaine synchronisation Wi-Fi. Sans Dropbox, vous copiez les livres par câble USB depuis la Bibliothèque : cliquez sur *Passer*.

> Dropbox n'est proposé que sur certains modèles de Kobo récents et à jour (d'après les informations disponibles : Forma, Sage, Elipsa, Elipsa 2E, Libra Colour ; Kobo ne publie pas de liste officielle). Si vous ne trouvez pas *Dropbox* dans le menu de votre Kobo, utilisez le câble USB.

La mise en place se fait une seule fois, en 5 minutes environ :

1. **Reliez la Kobo à Dropbox.** Sur la Kobo, connectée au Wi-Fi, ouvrez *Plus › Dropbox* et touchez *Associer* : un code s'affiche. Sur votre ordinateur ou votre téléphone, saisissez-le sur [kobo.com/dropbox](https://www.kobo.com/dropbox) et connectez-vous à Dropbox. Un dossier *Applications › Rakuten Kobo* apparaît dans votre Dropbox.
2. **Créez une app Dropbox** (gratuit), connecté au même compte : sur [dropbox.com/developers/apps/create](https://www.dropbox.com/developers/apps/create), choisissez *Scoped access*, puis *Full Dropbox* (nécessaire pour écrire dans le dossier de la Kobo), donnez-lui un nom unique, par exemple `kamome-votreprenom`, et cliquez sur *Create app*. Cette app ne sert qu'à vous : rien à publier ni à faire valider.
3. **Donnez-lui le droit d'écrire** : onglet *Permissions*, cochez `files.content.write` et `files.content.read`, puis cliquez sur *Submit* en bas de la page.
4. **Copiez la clé de l'app** : onglet *Settings*, copiez la valeur *App key*, collez-la dans kamome, puis *Enregistrer la clé*. Le *App secret* n'est pas nécessaire.
5. **Autorisez kamome** : cliquez sur *Ouvrir Dropbox pour autoriser*, acceptez, copiez le code affiché par Dropbox, collez-le dans kamome, puis *Relier Dropbox*.

kamome vérifie alors que le dossier de la Kobo existe et vous prévient s'il manque (c'est que l'étape 1 n'a pas été faite). L'accès Dropbox est chiffré dans la base et peut être retiré à tout moment avec *Déconnecter*.

Le compte Dropbox gratuit offre 2 Go, soit une dizaine de tomes. Quand la place manque, kamome retire de Dropbox les plus anciens livres qu'il y a lui-même déposés, et seulement ceux-là : vos autres fichiers ne sont jamais touchés.

### 3. Sources

kamome s'appuie sur Suwayomi, qui exécute des *extensions* : une par site source.

1. Collez l'**URL de votre dépôt d'extensions** (le lien vers son fichier d'index) et enregistrez. La liste des extensions disponibles apparaît.
2. **Installez les extensions** voulues. Filtrez par langue ou par nom pour vous y retrouver.
3. Certaines sources sont protégées par une page anti-robot : cochez **Utiliser FlareSolverr** (inclus dans kamome) pour que Suwayomi puisse la franchir.

### 4. Résumé

Un récapitulatif signale ce qui manque. Cliquez sur *Terminer* : vous arrivez sur l'accueil, prêt à chercher.

### Réglages à connaître

Dans *Réglages › Préférences* :

- **Langue préférée des chapitres** : la recherche interroge d'abord les sources dans cette langue ; les autres restent disponibles d'un clic.
- **Délai avant effacement** d'un livre jamais téléchargé (6 heures par défaut, voir plus bas).
- **Avis de livraison** par e-mail à chaque livre envoyé sur la liseuse.
- **Apparence** : thème système, clair ou sombre (aussi accessible par le bouton lune/soleil en haut de page).

Dans *Abonnements* : la fréquence de vérification des nouveaux chapitres (toutes les 60 minutes par défaut).

## Utilisation au quotidien

1. **Cherchez** un titre dans la barre de recherche, avec ou sans tome ni chapitre. Mots compris : `tome`, `t`, `vol`, `volume`, `chapitre`, `ch`, `c`, `chapter`, `dernier chapitre` ; listes avec des virgules (`tomes 1,4,7`), intervalles avec un tiret (`t1-3`).
2. **Ouvrez le manga** et vérifiez la correspondance MangaDex proposée : c'est elle qui permet de regrouper les chapitres en tomes. Confirmez-la une fois, kamome s'en souvient.
3. **Cochez des tomes** (ou *Tous les tomes*), ou envoyez un chapitre isolé, puis *Préparer les tomes cochés*. Si un tome est incomplet, kamome vous demande s'il faut le préparer quand même ou attendre.
4. **Suivez l'avancement** dans *Activité* : téléchargement, assemblage, conversion, livraison. Une tâche peut être annulée à tout moment, relancée si elle a échoué, et retirée de l'historique une fois terminée.
5. **Retrouvez vos livres** dans la *Bibliothèque* : téléchargement, envoi ou renvoi vers la liseuse, effacement du fichier. kamome ne garde aucun fichier : un livre est effacé du serveur dès qu'il est livré, une demi-heure après son téléchargement, ou au bout de quelques heures au plus. La Bibliothèque garde l'historique, et *Télécharger* ou *Envoyer* sur un livre effacé le reconstruit depuis sa source (suivez-le dans *Activité*, et téléchargez-le de là).
6. **Abonnez-vous** depuis la page d'un manga pour recevoir automatiquement chaque nouveau chapitre.

## Mettre les livres sur la liseuse

| | Automatique | Depuis la Bibliothèque |
|---|---|---|
| **Kindle, par e-mail** | Les chapitres sous la taille maximale partent seuls. | *Envoyer au Kindle* pour un tome, s'il passe sous la limite. |
| **Kindle, par câble USB** | | Bouton *Kindle (AZW3)* : branchez le Kindle et copiez le fichier dans son dossier `documents`. |
| **Kobo, par Dropbox** | Chaque livre préparé part dans Dropbox. | *Envoyer sur la Kobo* pour renvoyer un livre. |
| **Kobo, par câble USB** | | Bouton *Kobo* : branchez la Kobo, copiez le fichier à la racine, puis éjectez-la. |

Le fichier Kindle (AZW3) est fabriqué la première fois que vous le téléchargez (quelques secondes), puis gardé. Il affiche les vrais numéros de page et la lecture de droite à gauche, comme un fichier produit par KCC.

### Limites de taille (Kindle)

- **Amazon** accepte jusqu'à **50 Mo par e-mail** (et 25 pièces jointes au plus).
- **Votre messagerie** est en général plus stricte. Gmail plafonne les messages à 25 Mo, et une pièce jointe grossit d'environ un tiers une fois encodée dans l'e-mail. D'où la valeur par défaut de kamome : **24 Mo**.
- Vous pouvez régler cette limite entre 1 et 50 Mo dans *Réglages › E-mail*. kamome vérifie aussi la taille annoncée par le serveur d'envoi.
- Un tome complet dépasse souvent cette limite : il attend quelques heures dans la Bibliothèque, à télécharger pour une copie par câble USB ; ensuite, *Télécharger* le reconstruit.

## Installer kamome sur un serveur

Par défaut, l'interface n'écoute que sur `127.0.0.1:8080` : elle n'est joignable que depuis la machine qui la fait tourner. C'est volontaire. Sur un serveur, choisissez l'une des façons ci-dessous pour y accéder depuis vos autres appareils.

> **Les passkeys ne fonctionnent qu'en HTTPS, ou sur `localhost`.** Une adresse du type `http://192.168.1.20:8080` ne permet pas de se connecter. C'est une règle des navigateurs, pas de kamome.

### Avec votre propre domaine (HTTPS automatique)

1. Faites pointer un enregistrement DNS (A ou AAAA) de votre domaine vers le serveur, et ouvrez les ports **80** et **443**.
2. Copiez `.env.example` en `.env` et renseignez :
   ```dotenv
   DOMAIN=manga.exemple.fr
   ACME_EMAIL=vous@exemple.fr
   ```
   `ACME_EMAIL` est facultatif : Let's Encrypt ne s'en sert que pour vous prévenir si un certificat va expirer.
3. Démarrez avec le profil `public` :
   ```bash
   docker compose --profile public up -d
   ```
   Caddy, inclus, obtient et renouvelle tout seul les certificats Let's Encrypt.

### Derrière un reverse proxy existant

Gardez le démarrage par défaut, faites pointer votre proxy vers `127.0.0.1:8080`, et indiquez l'adresse publique dans `.env` :

```dotenv
PUBLIC_URL=https://manga.exemple.fr
```

Pour nginx, voir [docs/nginx.example.conf](docs/nginx.example.conf) : désactivez la mise en tampon pour que les gros téléchargements passent en flux, et transmettez les en-têtes `Host` et `X-Forwarded-*`.

### Sans domaine, par tunnel SSH

Depuis votre ordinateur, ouvrez un tunnel vers le serveur, puis utilisez http://localhost:8080 comme si kamome tournait chez vous :

```bash
ssh -L 8080:127.0.0.1:8080 vous@mon-serveur
```

Les passkeys sont liées à l'adresse du site. Si vous passez de `localhost` à un domaine, créez une nouvelle passkey sur la nouvelle adresse (en cas d'accès perdu, voir [Entretien](#entretien)).

## Entretien

- **Sauvegarde** : tout est dans `./data` (réglages, clé de chiffrement, base, Bibliothèque, données Suwayomi). Arrêtez la pile et copiez le dossier :
  ```bash
  docker compose down && cp -a data data-backup-$(date +%F) && docker compose up -d
  ```
  Gardez `data/app/secret.key` avec la base : sans elle, le mot de passe SMTP et l'accès Dropbox ne peuvent plus être déchiffrés, et il faudra les ressaisir.
- **Mise à jour** :
  ```bash
  git pull && docker compose up -d --build
  ```
  La base de données se met à jour toute seule au démarrage.
- **Accès perdu** (passkey supprimée, appareil perdu) : la commande ci-dessous révoque toutes les passkeys et sessions, puis affiche un nouveau code de configuration dans les journaux.
  ```bash
  docker compose exec app kamome reset-auth
  ```
- **Fuseau horaire et port** : réglez `TZ` et `APP_PORT` dans `.env` (voir `.env.example`).
- **Mémoire** : KCC convertit les images avec 3 processus en parallèle. N'augmentez `KAMOME_KCC_WORKERS` que si la limite mémoire du conteneur de l'appli (`mem_limit` dans `compose.yaml`) le permet.
- **Désinstallation** : `docker compose down`, puis supprimez le dossier du projet (avec `./data` si vous ne gardez pas votre Bibliothèque).

## Dépannage

**Le Kindle ne reçoit rien.** Vérifiez d'abord que l'adresse d'envoi est dans la liste des e-mails approuvés d'Amazon : c'est presque toujours ça. Utilisez *Tester l'envoi au Kindle* dans *Réglages › E-mail*, et regardez le journal de la tâche dans *Activité*. Amazon peut mettre quelques minutes à livrer, et le Kindle doit être en Wi-Fi.

**Un tome n'est pas parti par e-mail.** Il dépasse la taille maximale : il est dans la Bibliothèque. Téléchargez la version *Kindle (AZW3)* et copiez-la par câble USB.

**Le code de configuration a expiré.** `docker compose restart app`, puis relisez les journaux.

**Impossible de créer ou d'utiliser une passkey.** L'adresse doit être en HTTPS, ou `localhost`. Voir [Installer kamome sur un serveur](#installer-kamome-sur-un-serveur).

**La Kobo n'a pas de menu Dropbox.** Votre modèle ne le propose pas, ou n'est pas à jour : copiez les livres par câble USB (bouton *Kobo* dans la Bibliothèque).

**« Dropbox est relié, mais le dossier est introuvable ».** Reliez d'abord la Kobo à Dropbox depuis la liseuse (point 1 de l'étape Dropbox), puis cliquez sur *Vérifier*.

**Une recherche ne trouve rien.** Vérifiez qu'au moins une extension est installée (*Réglages › Sources*), et essayez le titre seul, sans tome ni chapitre. Une source protégée peut demander d'activer FlareSolverr.

**Une tâche reste longtemps sur « téléchargement ».** Certaines sources sont lentes ; au-delà de 30 minutes, la tâche échoue et peut être relancée depuis *Activité*.

## Développement

Voir [CONTRIBUTING.md](CONTRIBUTING.md). Tout l'outillage tourne dans un conteneur : pas besoin de Python sur votre machine.

```bash
docker compose -f compose.dev.yaml run --rm dev sh -c "uv run ruff format . && uv run ruff check . && uv run mypy && uv run pytest -q"
```

Les choix de conception sont consignés dans [docs/adr](docs/adr).

## Avertissement

kamome est un outil indépendant. Il n'est affilié ni à Amazon, ni à Kobo, ni à Dropbox, ni à MangaDex, ni à Suwayomi, ni à KCC, ni à calibre. Il ne fournit, ne nomme et ne recommande aucune source ni aucun dépôt d'extensions. Ce que vous téléchargez, et d'où, relève de votre responsabilité. Respectez le droit d'auteur et les conditions des services que vous utilisez, et soutenez les éditions officielles.

## Licence

[MIT](LICENSE)
