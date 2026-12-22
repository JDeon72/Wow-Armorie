# Armurerie WoW Forever — brief projet pour Vibe

## Contexte

Site communautaire pour un groupe de joueurs de **World of Warcraft: Forever**
(Classic+, sorti le 4 novembre 2026). Chaque joueur a un compte, importe ses
personnages en collant l'export de l'addon **ForeverCharacterExport** (v0.3.0),
et tout le groupe peut consulter les fiches, une synthèse, organiser les
donjons et échanger des besoins de composants.

Inspiration visuelle : l'armurerie officielle
`https://worldofwarcraft.blizzard.com/fr-fr/forever/eu/armory/character/<nom>`
(thème sombre, couleurs de classe, silhouette d'équipement). Ne pas copier
d'assets Blizzard : icônes et logos à faire soi-même ou en CSS.

Ce fichier est un point de départ. Tout ce qui est marqué **[à vérifier]**
doit être confronté à l'état réel du homelab avant d'agir.

## Architecture (même modèle que le site Voyage Corse)

- `public/` : front statique HTML/CSS/JS vanilla, **pas de build**, servi par
  un conteneur `nginx:alpine`.
- `api/` : Flask + SQLite (volume `api/data/`, gitignored), servi derrière
  `location /api/` de nginx.
- Déploiement : Docker Compose sur la VM `mydocker`, réseau `net` partagé avec
  SWAG, conf `proxy-confs` dédiée, dépôt Gitea, édition VS Code.
- Avant tout déploiement : lire le `docker-compose.yml` réel, le dossier
  `proxy-confs` de SWAG et le CLAUDE.md racine du homelab **[à vérifier]**.
  Les modèles dans `deploy/` sont à adapter, pas à copier tels quels.
- Sous-domaine suggéré : `wow.familledeon.fr` **[à vérifier]**. L'enregistrement
  DNS OVH est une action manuelle, hors de portée de Vibe.

### Écart volontaire avec le site Corse : authentification

Le site Corse est derrière Authelia. Ici, les joueurs sont des personnes
extérieures au foyer et le choix est de **vrais comptes avec mot de passe
gérés par l'API**. Donc :

- **Ne pas** mettre `authelia-location.conf` / `authelia-server.conf` devant ce
  site. L'authentification est faite par Flask.
- Comme le site est exposé publiquement, la sécurité applicative est
  indispensable (voir plus bas).

## Navigation et organisation des onglets (validée par l'utilisateur)

Deux niveaux de barres d'onglets, toujours visibles une fois connecté.

**Barre 1 — onglets globaux (communs à tous)**
`Synthèse` · `Donjon` · `Besoins de compo` · `Trucs & astuces` · `Admin`
(l'onglet Admin n'apparaît que pour les admins).

**Barre 2 — un onglet par joueur** (son pseudo). Le joueur connecté est affiché
en premier et mis en évidence. Au-delà de ~8 joueurs, la barre défile
horizontalement (ou passe en liste déroulante sur mobile).

**Dans l'onglet d'un joueur — sous-onglets**
`Profil` · un sous-onglet **par personnage** (nom du perso, couleur de classe)
· `+ Importer un perso` (visible seulement pour le propriétaire).
- `Profil` : jours de disponibilité, personnage emmené en donjon (modifiables
  par le propriétaire, lisibles par tous), liste de ses persos.

**Dans un sous-onglet personnage — 4 vues**
`Fiche` · `Historique` · `Améliorations` · `Besoins`
- `Fiche` : armurerie (équipement, stats, sacs, métiers, talents/sorts, quêtes,
  réputations) avec bandeau et date du dernier import.
- `Historique` : voir section 3 bis (stats, temps de jeu, métiers).
- `Améliorations` : suggestions calculées (section 7).
- `Besoins` : besoins de compo **de ce personnage** (créer, modifier, voir qui
  propose de fournir).

**Onglet global `Besoins de compo`** : synthèse de **tous** les besoins ouverts
de tous les joueurs, filtrable (métier, joueur, statut), avec le bouton
« Je peux fournir ». C'est la même donnée que l'onglet `Besoins` d'un perso,
vue d'ensemble.

**URLs (routage par hash, comme les autres sites vanilla du homelab)** :
`#/synthese`, `#/donjon`, `#/besoins`, `#/astuces`, `#/admin`,
`#/joueur/<pseudo>/profil`, `#/joueur/<pseudo>/<perso>/<fiche|historique|ameliorations|besoins>`.
Les liens sont partageables et le bouton « retour » du navigateur fonctionne.
Toujours encoder pseudo et nom de perso dans le hash et les valider.

## Fonctionnalités

### 1. Comptes
- Inscription : pseudo + mot de passe + **code d'invitation** (variable
  d'environnement `INVITE_CODE`, jamais dans le dépôt). Sans code valide,
  pas de création de compte.
- Connexion / déconnexion. Mot de passe haché (`werkzeug.security`, scrypt ou
  pbkdf2), session par cookie `HttpOnly`, `Secure`, `SameSite=Lax`.
- Limitation des tentatives de connexion (par IP et par pseudo).
- Chaque joueur ne modifie que **ses** personnages et **ses** données.
- Tout le reste est lisible par tout joueur connecté (pas de lecture anonyme).

### 2. Fiche personnage (style armurerie)
Onglets de la fiche :
- **Équipement** : 19 emplacements autour d'une silhouette, qualité par couleur
  (Médiocre gris, Commun blanc, Inhabituel vert, Rare bleu, Épique violet),
  durabilité, emplacements vides visibles.
- **Statistiques** : stats primaires, attaque/armure, critique/toucher/hâte,
  évitement, sorts et mana.
- **Métiers et compétences** : barres de progression (ex. Couture 44/75).
- **Talents et sorts**.
- **Sacs** (contenu agrégé par objet) et argent.
- **Quêtes** (journal en cours, à rendre).
- **Réputations**.
- Bandeau : nom, royaume, race, classe, niveau, faction, XP, zone, **date du
  dernier import**.

### 3. Import
- Un champ de texte où l'on colle l'export complet.
- Le parseur tourne **côté serveur** (`api/parser.py`).
- Clé d'unicité d'un personnage : `(name, realm)`. Recoller le même perso le
  **met à jour**, ne crée pas de doublon. Un perso appartient au joueur qui l'a
  importé en premier ; refuser l'import si le couple existe chez un autre joueur.
- **Historique conservé** : chaque import crée une entrée datée dans
  `character_imports` (texte brut compressé + résumé : niveau, niveau d'objet
  moyen, temps de jeu, argent). Aucun import n'est jamais écrasé. Le texte brut
  permet de ré-analyser plus tard avec un parseur amélioré, sans que le joueur
  recolle.
- La fiche affichée = **dernier import**, fusionné avec les sections connues
  plus tôt (voir règles de fusion ci-dessous).
- Taille maximale du collage : 500 Ko.
- Voir « Notes sur le format d'export » plus bas.

#### Règles de mise à jour d'une fiche (nouvel import du même perso)
- **Remplacé** par le nouvel import : tout ce qui vient du jeu (niveau,
  équipement, stats, sacs, métiers, talents, sorts, quêtes, réputations…).
- **Jamais touché par un import** : rôles cochés, jours de disponibilité,
  personnage donjon, places de donjon, besoins de compo et leurs offres.
- **Section « non collectée » ou périmée** dans le nouvel import (banque pas
  ouverte, chemins de vol, temps de jeu non reçu) : **ne pas écraser** la valeur
  déjà connue. Garder l'ancienne avec sa date, affichée comme « données du
  <date> », jamais comme actuelle. Une valeur `<empty>` réelle (réponse vide de
  l'API) est en revanche une information et remplace l'ancienne.
- Import refusé si `(name, realm)` appartient à un autre joueur.
- Si le nouvel import est identique au précédent (même contenu), ne pas créer
  d'entrée d'historique, seulement actualiser la date de dernier import.

### 3 bis. Historique d'un personnage
Vue `Historique` du sous-onglet personnage, en trois blocs :
- **Évolution des stats** : courbes (niveau, niveau d'objet moyen, stats
  primaires, vie/mana max, critique, armure, or).
- **Temps de jeu** : temps total et temps du niveau en cours, durée gagnée entre
  deux imports, temps moyen par niveau.
- **Métiers** : une courbe par métier et compétence secondaire (Couture,
  Enchantement, Cuisine, Pêche, Secourisme…), avec un **sélecteur d'axe** :
  **« Par niveau »** (axe = niveau du personnage) ou **« Par date »** (axe =
  date d'import). Même sélecteur disponible pour les autres courbes.
- Liste des imports (date, niveau, niveau d'objet moyen) avec accès à la
  comparaison.
- **Comparaison entre deux imports** : objets changés par emplacement, métiers
  montés, niveaux gagnés, quêtes terminées (ids nouvellement dans la liste),
  nouveaux sorts.
- Le temps de jeu sert d'axe du temps quand il est disponible (sinon la date
  d'import).
- Stockage : texte brut compressé (zlib), index sur `(character_id,
  imported_at)`. Prévoir une purge manuelle par l'admin (voir Admin), pas de
  purge automatique.

### 4. Rôles et préférence donjon
- Chaque personnage a des **cases à cocher de rôles possibles** : Tank, DPS,
  Healer (plusieurs possibles). Rôles saisis à la main : l'export ne contient
  pas la spécialisation de façon exploitable.
- Chaque joueur désigne **le personnage qu'il veut emmener en donjon** (un seul
  par défaut) et coche les **jours de la semaine** où il est disponible, dans
  le sous-onglet `Profil` de son onglet joueur.

### 5. Onglet Synthèse
- Nombre de personnages par classe, par faction, par joueur.
- Répartition des niveaux (histogramme ou tranches).
- Tableau de tous les personnages : joueur, nom, classe, niveau, rôles,
  niveau d'objet moyen calculé, dernière mise à jour. Tri et filtres.

### 6. Onglet Donjon
- Sélecteur de **jour de la semaine**.
- 5 places : **1 Tank, 3 DPS, 1 Healer**.
- Pour chaque place : liste des personnages éligibles (rôle coché + joueur
  disponible ce jour-là). Un joueur n'occupe qu'**une seule place** par jour.
- Indicateur « groupe complet » ou ce qui manque (« il manque un tank »).
- Choix d'un personnage par place enregistré par jour ; visible par tous.

### 7. Suggestions d'amélioration (calculées depuis l'export)
Priorités demandées : équipement, métiers, talents/sorts. Règles v1 :
- **Équipement** : emplacements vides (hors Tabard, Chemise, Munitions),
  durabilité < 50 %, objets de qualité Médiocre, niveau d'objet très inférieur
  au niveau du personnage, objets cassés.
- **Métiers** : compétence proche du plafond de palier (ex. 70/75), métier
  principal manquant par rapport au niveau.
- **Talents et sorts** : points de talent disponibles non dépensés (dans
  l'export) ; rangs de sorts supérieurs apprenables d'après le niveau, calculés
  avec `GET /api/v1/classes/{classe}` de ForeverDB (aptitudes, rangs, niveau
  d'apprentissage) comparé aux identifiants de sorts de l'export.
- Chaque suggestion : libellé court, gravité (info / conseil / urgent).
- **Avec ForeverDB** (section 11) : sorts à apprendre, recettes de métier
  accessibles, recommandations d'objets par emplacement. Sans clé ou si l'API
  est indisponible, seules les règles ci-dessus (calculées depuis l'export)
  s'affichent : l'enrichissement est toujours facultatif.

### 8. Besoins de compo (onglet global + vue par personnage)
Fonctionnement décidé : **les joueurs postent leurs besoins à la main** et les
autres cochent « je peux fournir ».
- Un besoin : objet (texte libre), quantité, métier concerné (optionnel),
  personnage destinataire, note, statut (ouvert / comblé).
- Sur un besoin, un autre joueur peut cocher **« Je peux fournir »**
  (avec le personnage qui détient l'objet).
- Le demandeur peut marquer le besoin comme comblé, le modifier, le supprimer.
- Vue d'ensemble de tous les besoins ouverts dans l'onglet global
  `Besoins de compo`, filtrables par métier, joueur et statut ; vue
  `Besoins` d'un personnage = ses propres besoins uniquement.
- **Aide en option (v1.1)** : lors de la saisie d'un besoin, afficher quels
  personnages du groupe ont déjà cet objet dans leurs sacs d'après le dernier
  import (nom d'objet exact, tolérance de casse).

### 9. Mode admin
Réservé aux comptes avec `is_admin = 1`. **Contrôle côté serveur sur chaque
route** `/api/admin/*` (masquer l'onglet côté front ne suffit pas).

**Création du premier admin** : variable d'environnement `ADMIN_USERNAME`
(`.env`, non versionné). Le compte portant ce pseudo devient admin à
l'inscription, ou au démarrage s'il existe déjà. Jamais de compte admin par
défaut avec mot de passe connu.

**Gestion des comptes**
- Liste des joueurs (pseudo, date d'inscription, dernière connexion, nombre de
  persos), recherche.
- Réinitialiser le mot de passe (mot de passe temporaire, changement forcé à la
  prochaine connexion).
- Désactiver / réactiver un compte (un compte désactivé ne peut plus se
  connecter et ses sessions sont invalidées).
- Supprimer un compte, avec choix : supprimer aussi ses personnages et leur
  historique, ou les conserver rattachés à un compte « orphelin ».
- Promouvoir / rétrograder un admin. **Impossible de rétrograder ou supprimer le
  dernier admin.**

**Paramètres de l'outil** (table `settings`)
- Code d'invitation : afficher, régénérer (stocké en base, la variable
  d'environnement ne sert que de valeur initiale).
- Inscriptions ouvertes / fermées.
- Taille maximale d'un import, limites de tentatives de connexion.
- Liste des jours/rôles et libellés si besoin plus tard.

**Modération**
- Voir, modifier ou supprimer n'importe quel personnage, besoin de compo,
  offre ou place de donjon.
- Supprimer des entrées d'historique d'un personnage (purge ciblée, par
  ancienneté ou entièrement).

**Réinitialisations (zone dangereuse)**
Chaque action est séparée, avec **confirmation en saisissant un mot précis**
(ex. `RESET`) et une **sauvegarde automatique du fichier SQLite** juste avant
(`api/data/backups/AAAA-MM-JJ_HHMM.sqlite`, rotation des 10 dernières) :
- vider les besoins de compo,
- vider les places de donjon et disponibilités,
- vider les historiques d'import (en gardant la fiche courante),
- supprimer tous les personnages,
- réinitialiser toute la base (comptes admin conservés, ou option complète).
- Télécharger une sauvegarde de la base et restaurer à partir d'un fichier.

**Journal d'audit** (`audit_log`) : date, admin, action, cible. Visible dans
l'onglet Admin, jamais modifiable depuis l'interface.

### 10. Version de l'addon et onglet « Trucs & astuces »
**Vérification de version**
- Le parseur lit la version de l'addon dans l'en-tête de l'export
  (`# ForeverCharacterExport 0.3.0 | WoW ...`) et la stocke sur chaque import
  (`addon_version`), avec la version du jeu et le numéro de build.
- Trois réglages admin : `addon_latest_version` (dernière version connue),
  `addon_min_version` (version minimale acceptée) et `addon_download_url`.
  **Valeurs initiales** (page CurseForge consultée le 2026-11-17) :
  - `addon_download_url` = `https://www.curseforge.com/wow/addons/forever-character-export`
  - `addon_latest_version` = `0.3.0` (publiée le 8 novembre 2026)
  - `addon_min_version` = `0.3.0` tant que le parseur n'a été testé que sur
    cette version ; l'abaisser seulement après avoir testé une version plus
    ancienne.
  - Code source de l'addon (auteur Yayo_, licence MIT) :
    `https://github.com/yayokorea/ForeverCharacterExport`. Utile pour suivre
    l'évolution du format d'export.
  Ces réglages restent modifiables par l'admin.
- À l'import : version < minimale → **import refusé** avec un message clair et
  le lien de mise à jour ; version < dernière version → import accepté avec un
  **avertissement** « addon obsolète » ; export sans version lisible →
  avertissement et traitement en mode tolérant.
- Affichage : badge de version sur chaque fiche (à jour / obsolète) et bandeau
  d'alerte dans l'onglet du joueur si l'un de ses persos a été importé avec une
  ancienne version.
- Comparaison de versions en semver (numérique par segment, jamais en chaîne).
- Option future : détection automatique de la dernière version (page CurseForge
  ou dépôt GitHub). L'API CurseForge demande une clé **[à vérifier]** ; pas en
  v1, la saisie manuelle par l'admin suffit.
- Mise en garde de l'auteur sur CurseForge : l'addon est construit pour un
  build précis du jeu (70790 sur la page) et « les autres builds ne sont pas
  supportés ». L'export de référence de ce projet vient du build 70938 et
  indique `addon runtime-verified: false`. Le parseur doit donc rester tolérant,
  stocker `game_version` / build sur chaque import, et l'interface peut afficher
  un avertissement discret quand le build diffère de celui validé.

**Onglet `Trucs & astuces`** (contenu éditable par l'admin, stocké en base)
- Installer l'addon : lien de téléchargement (réglage `addon_download_url`,
  page CurseForge de l'addon) et version actuelle attendue.
- Utilisation en jeu : taper `/fce` ou cliquer sur le bouton de la minicarte
  pour lancer l'export complet, puis copier le texte ; clic droit sur le bouton
  pour un rapport de diagnostic.
- Procédure d'export en jeu et de collage sur le site, pas à pas.
- Conseils : ouvrir la banque et un maître de vol avant d'exporter pour que ces
  sections soient collectées, attendre la réception du temps de jeu, exporter
  régulièrement pour nourrir l'historique.
- Explication du site (rôles, disponibilités, besoins de compo).

### 11. Intégration ForeverDB (base de données de jeu)
Source : API ForeverDB, `https://foreverdb.net/developers` (consultée le
2026-11-17). Données extraites du client WoW Forever à chaque build : objets,
sorts, quêtes, PNJ vendeurs, donjons, classes (aptitudes et arbres de talents),
professions et recettes, ensembles, zones, builds.

**Module déjà écrit : `api/foreverdb.py`** (tests : `tests/test_foreverdb.py`,
sans réseau). Il gère : clé côté serveur, User-Agent qui nomme l'appli, cache
SQLite, quota journalier de sécurité (4 000/jour pour rester sous les 5 000
gratuits), limite par minute (25 sur 30), blocage sur 429/402, repli sur le
cache périmé si l'API est indisponible, purge du cache à chaque nouveau build.

**Conditions à respecter (règles de l'API)**
- **Crédit visible** « Data from ForeverDB.net » avec lien vers
  `https://foreverdb.net` partout où les données sont affichées (obligatoire en
  gratuit) : pied de page de toutes les pages + onglet Trucs & astuces.
  `ForeverDB.status()["credit_html"]` fournit le HTML exact.
- **La clé ne quitte jamais le serveur** : variable `FOREVERDB_API_KEY` dans le
  `.env` non versionné ; le navigateur n'appelle que nos routes `/api/fdb/...`.
- Ne pas revendre ni redistribuer les données : le site n'est lisible que par
  des joueurs connectés, aucune route n'expose le cache brut.
- Limites : 5 000 requêtes/jour et 30/minute (gratuit, tout le compte). Au-delà,
  429 (Retry-After) ou 402 (abonnement requis, 5,99 $/mois pour 10 000/jour).
- Un nom d'application dans le User-Agent est obligatoire (Cloudflare refuse
  le User-Agent par défaut de Python, erreur 1010).
- Type de clé : demander une clé **site web** (un site, vérifié avec
  l'identifiant développeur) et déclarer le domaine du site **[à vérifier
  auprès de ForeverDB : les appels partent du serveur, sans en-tête Origin]**.

**Actions manuelles de l'utilisateur** (hors de portée de Vibe)
1. Se connecter à `https://foreverdb.net/developers` avec Battle.net et
   demander l'accès (usage, e-mail, accord sur le crédit) ; attendre
   l'approbation de ForeverDB.
2. Créer une clé et la placer dans le `.env` du serveur.
3. Lancer **une fois** `python scripts/probe-foreverdb.py` depuis le homelab :
   il enregistre ~12 vraies réponses dans `tests/fixtures/foreverdb/`.

**Point d'attention : schémas non documentés.** La page décrit les endpoints et
les paramètres mais pas les noms de champs des réponses (hors quelques noms
comme `liveClient`, `betaEvent`, `learnedFrom`, `meta.total`). Le client renvoie
donc `data` et `meta` tels quels. **Ne pas deviner les champs** : écrire les
adaptateurs (`api/fdb_adapters.py`) à partir des fichiers de la sonde, avec des
tests sur ces fichiers.

**Usages prévus** (tous facultatifs : le site fonctionne sans ForeverDB)
1. **Besoins de compo** : recherche d'objet avec complétion
   (`GET /api/v1/items?q=`), enregistrement de l'`item_id` dans `needs` pour
   rapprocher un besoin des sacs des autres joueurs (l'export donne les
   identifiants d'objets : la jointure se fait sur l'identifiant, pas sur le
   nom localisé).
2. **Métiers** : `GET /api/v1/professions/{slug}` donne les recettes avec
   couleurs de compétence (orange/jaune/vert/gris), composants, lieu
   d'apprentissage. Suggestion : « recettes utiles à ton niveau » et besoin
   pré-rempli avec leurs composants. Correspondance compétence → slug :
   Tailoring 197 `tailoring`, Enchanting 333 `enchanting`, Cooking 185
   `cooking`, Fishing 356 `fishing`, First Aid 129 `first-aid` (confirmés par
   l'export de référence) ; Alchemy 171, Blacksmithing 164, Engineering 202,
   Leatherworking 165, Herbalism 182, Mining 186, Skinning 393 **[à vérifier
   sur de vrais exports]**.
3. **Sorts à apprendre** : `GET /api/v1/classes/{classe}` (token de classe de
   l'export en minuscules : `priest`) comparé aux sorts connus.
4. **Talents** : noms et descriptions des talents achetés ; lien vers le
   calculateur de talents ForeverDB pour les points non dépensés
   (`https://foreverdb.net/classes?go=talents`).
5. **Équipement** : par emplacement vide, objets de qualité Inhabituel ou plus
   au niveau du personnage (`items?slot=&minLevel=&maxLevel=&quality=`), avec
   lien vers le planificateur de stuff ForeverDB (`https://foreverdb.net/gear`).
   Le filtre de liste ne distingue pas le type d'armure (tissu, cuir…) :
   n'afficher une recommandation qu'après avoir vérifié le type d'armure sur la
   fiche détaillée de l'objet, sinon seulement le lien **[à vérifier]**.
6. **Titres des quêtes terminées** : l'export ne donne que des identifiants
   (112 pour Katet, titres non résolus). Résoudre à la demande, quelques
   identifiants à la fois (`GET /api/v1/quests/{id}`), cache 30 jours, jamais
   toute la liste d'un coup (consommerait le quota).
7. **Version du jeu** : comparer `build` de l'export à celui de
   `GET /api/v1/meta` ; badge « build différent » sur la fiche.
8. **Donjons** (option) : niveaux des instances (`GET /api/v1/dungeons`) pour
   signaler dans l'onglet Donjon les persos trop bas.

**Routes ajoutées** (authentification joueur obligatoire, jamais publiques)
- `GET /api/fdb/items/search?q=` (complétion), `GET /api/fdb/items/<id>`
- `GET /api/characters/<id>/enrichment` : suggestions et libellés issus de
  ForeverDB pour un perso (champ `source: "foreverdb"`, `build`, et
  `degraded: true` si l'API était indisponible)
- Admin : `GET /api/admin/fdb` (clé présente oui/non, requêtes du jour, build
  connu, taille du cache), `POST /api/admin/fdb/purge`

**Tables** : `fdb_cache`, `fdb_usage`, `fdb_state` (créées par
`ForeverDB.__init__` ; ajouter `needs.item_id`).

## Modèle de données (SQLite)

- `users(id, username UNIQUE, pw_hash, created_at, last_login_at,
  dungeon_character_id, is_admin, is_active, must_change_password)`
- `characters(id, user_id, name, realm, race, class_token, faction, level,
  roles_tank, roles_dps, roles_healer, data_json, raw_export, imported_at,
  UNIQUE(name, realm))`
- `character_imports(id, character_id, imported_at, played_seconds, level,
  avg_ilvl, money_copper, addon_version, game_version, raw_export_z BLOB,
  data_json)`
  (index `(character_id, imported_at)`)
- `settings(key PRIMARY KEY, value)` (dont `addon_latest_version`,
  `addon_min_version`, `addon_download_url`, `invite_code`, `registration_open`)
- `tips(id, position, title, body, updated_at)` (contenu de Trucs & astuces)
- `audit_log(id, at, admin_user_id, action, target, detail)`
- `availability(user_id, weekday, PRIMARY KEY(user_id, weekday))` (weekday 0-6)
- `dungeon_slots(weekday, role, character_id, user_id,
  PRIMARY KEY(weekday, role, character_id))`
  avec contrainte logique : un joueur, une place par jour.
- `needs(id, user_id, character_id, item_name, quantity, profession, note,
  status, created_at)`
- `need_offers(need_id, user_id, character_id, created_at,
  PRIMARY KEY(need_id, user_id))`

Migrations automatiques au démarrage (`PRAGMA table_info` + `ALTER TABLE`),
comme sur le site Corse, pour ne jamais casser une base existante.

## Routes API (contrat front ↔ back)

- `POST /api/register`, `POST /api/login`, `POST /api/logout`, `GET /api/me`
- `GET /api/characters`, `GET /api/characters/<id>`
- `POST /api/characters/import` (corps : texte brut de l'export)
- `PUT /api/characters/<id>` (rôles), `DELETE /api/characters/<id>` (propriétaire)
- `GET /api/users` (liste des joueurs pour la barre 2), `GET /api/users/<pseudo>`
- `GET /api/addon` (version attendue, version minimale, lien), `GET/PUT /api/tips`
- `GET /api/characters/<id>/series?metric=<stat|metier|temps>&axis=<niveau|date>`
- `GET /api/characters/<id>/history`, `GET /api/characters/<id>/diff?from=<importId>&to=<importId>`
- `GET/PUT /api/availability` (jours + personnage donjon du joueur connecté)
- `GET /api/synthese`
- `GET /api/dungeon?day=<0-6>`, `PUT /api/dungeon` (place d'un joueur)
- `GET /api/needs` (filtres `character_id`, `user_id`, `profession`, `status`),
  `POST /api/needs`, `PUT/DELETE /api/needs/<id>`,
  `PATCH /api/needs/<id>/status`, `POST/DELETE /api/needs/<id>/offer`

- Admin (toutes protégées par `is_admin`, toutes écrites dans `audit_log`) :
  `GET /api/admin/users`, `POST /api/admin/users/<id>/reset-password`,
  `PATCH /api/admin/users/<id>` (actif, admin), `DELETE /api/admin/users/<id>`,
  `GET/PUT /api/admin/settings`, `POST /api/admin/invite/regenerate`,
  `DELETE /api/admin/characters/<id>`, `DELETE /api/admin/history/<characterId>`,
  `POST /api/admin/reset/<scope>` (corps : mot de confirmation),
  `GET /api/admin/backup`, `POST /api/admin/restore`, `GET /api/admin/audit`

Le front dégrade proprement (message d'attente) si l'API ne répond pas.

## Notes sur le format d'export (ForeverCharacterExport 0.3.0)

Format texte structuré, observé sur un export réel (personnage Katet, gnome
prêtresse Alliance, niveau 12, royaume `CAMWOW EU4 Realm 5 PvE`, locale frFR) :

- En-tête : `# ForeverCharacterExport 0.3.0 | WoW 1.60.1 (build 70938 ...)`,
  puis `# captured <date>`, `# tags: ...`.
- Sections `## nom  [api ok=N empty=N not_read=N]` :
  `character`, `equipment`, `bags`, `bank`, `quests`, `talents`, `spells`,
  `pet`, `actionbars`, `skills`, `reputation`, `currency`, `auras`,
  `flightpaths`, `addons`, puis `coverage`, `# end`.
- Valeurs `clé: valeur` (ex. `level: 12`, `class: Prêtresse (token PRIEST, id 5)`,
  `race: Gnome (token Gnome, id 7)`, `faction: Alliance (...)`).
- États d'une valeur : `<empty: ...>` (vide réel), `<not_collected: ...>` (non
  lu, **pas une preuve d'absence**), `<restricted: ...>`, `<unsupported>`,
  `<error>`, `[stale ...]` (instantané ancien, pas une lecture en direct).
  Le parseur doit conserver cette distinction (ne pas traiter « non collecté »
  comme « vide »).
- Équipement : une ligne par emplacement, ex.
  `Chest (ChestSlot, slot 5): Robe blanche en lin (6241) quality=2 (Uncommon)
  ilvl=10 durability=32/45 (71%) type=...` ou `<empty slot>`.
- Sacs : lignes `- Nom (itemID) xN` dans la liste agrégée, avec le détail par sac
  plus bas.
- Métiers : section `skills`, lignes `- Couture 44/75 [id ... cat ...]`.
  Les lignes sont **dupliquées** (compétence + parent) : dédoublonner par nom.
- Talents : `points: N spent / N available`.
- Noms localisés : l'export dépend de la langue du client (ici frFR). Prévoir
  les noms de classe/race en français **et** les tokens anglais (`PRIEST`,
  `Gnome`), de préférence se baser sur les tokens pour la logique.
- Le parseur doit être tolérant : section absente, version d'addon différente,
  ligne inconnue → ignorer sans planter, remonter un avertissement à l'import.
- Fournir un export réel dans `tests/fixtures/export-katet.txt` pour les tests.
- **Ne jamais** stocker ou afficher les numéros de compte ou identifiants autres
  que ceux de l'export de jeu.

## Sécurité (site public)

- Échappement HTML (`html.escape`) + validation de longueur sur **toutes** les
  entrées avant stockage (fonction `clean()` comme sur le site Corse). Côté
  front, insérer via `textContent`, jamais `innerHTML` avec des données saisies.
- Protection CSRF : cookie `SameSite=Lax` + contrôle de l'en-tête `Origin` sur
  les requêtes qui modifient des données.
- Limitation de débit sur `/api/login` et `/api/register`.
- Taille maximale de corps de requête (500 Ko pour l'import).
- En-têtes de sécurité via nginx (`X-Content-Type-Options`, `Referrer-Policy`,
  CSP stricte sans scripts externes).
- Secrets (`SECRET_KEY`, `INVITE_CODE`) dans un fichier `.env` non versionné.
- Variables d'environnement lues par `app.py` : `DB_PATH`, `SECRET_KEY`,
  `INVITE_CODE` et `ADMIN_USERNAME` (valeurs initiales), `ADDON_LATEST`,
  `ADDON_MIN`, `SESSION_SECURE=1` (cookie Secure, à activer en production),
  `TRUST_PROXY=1` (derrière SWAG : sinon le contrôle d'`Origin` rejette les POST).
- **À faire avant la prod** : refuser de démarrer sans `SECRET_KEY` (sinon clé
  aléatoire à chaque démarrage : sessions perdues, incompatible multi-workers).
  La limitation de connexion est en mémoire (par processus). Un admin peut
  ré-importer le personnage d'un autre joueur, alors que la règle générale est
  le refus : à trancher.
- Actions destructrices admin : confirmation par mot saisi + sauvegarde
  automatique avant exécution + entrée dans `audit_log`.
- Un mot de passe temporaire n'est jamais journalisé ni stocké en clair.
- Sauvegarde : ajouter `api/data/` au job Duplicati existant **[à vérifier]**.

## Structure du dépôt

```
wow-armurerie/
  VIBE.md
  public/        index.html, css/, js/
  api/           app.py ✅, parser.py ✅, foreverdb.py ✅, admin.py ✅,
                 dev_server.py, suggestions.py ✅, fdb_adapters.py, Dockerfile,
                 data/ (SQLite + backups/)
  deploy/        docker-compose.snippet.yml, wow.subdomain.conf.sample
  tests/         fixtures/export-katet.txt, fixtures/foreverdb/ (sonde),
                 test_parser.py ✅, test_foreverdb.py ✅, test_app.py ✅,
                 test_suggestions.py ✅
  scripts/       probe-foreverdb.py ✅
  docs/          roadmap.md
```

## Ordre de travail proposé

0. Squelette du routage par hash dans `public/`, d'après la navigation validée
   (voir « Navigation et organisation des onglets »).
1. ✅ FAIT : `api/parser.py` + `tests/test_parser.py` (49 tests, export réel de
   Katet) et `api/foreverdb.py` + `tests/test_foreverdb.py` (15 tests, sans
   réseau). Lancer : `python -m unittest discover -s tests -v`.
   Ensuite : sonde ForeverDB (section 11), puis `api/fdb_adapters.py`.
2. ✅ FAIT, testé : `api/app.py` (comptes, import avec historique et fusion
   des sections non collectées, personnages, rôles, joueurs, disponibilités,
   synthèse, donjon, besoins de compo) et `tests/test_app.py`. Migrations
   automatiques (`MIGRATIONS` + `init_db()`). Décision : sur l'onglet Donjon,
   tout joueur connecté peut placer ou retirer un personnage éligible (pas
   seulement le propriétaire).
3. ✅ TESTÉ : `api/admin.py` (comptes, réglages, modération, zone dangereuse
   avec sauvegarde auto, sauvegarde/restauration, audit), `/api/addon`,
   `/api/tips` et `/api/change-password`. Les tests d’administration sont dans
   `tests/test_app.py`. Point à surveiller : la restauration écrit dans la
   connexion de la requête (`src.backup(db())`) ; en cas de « database is
   locked », utiliser une connexion dédiée.
4. ✅ FAIT pour les règles locales : `api/suggestions.py` (équipement, métiers,
   points de talent), exposé par `GET /api/characters/<id>` et testé dans
   `tests/test_suggestions.py`. L’enrichissement ForeverDB reste à faire.
5. Historique : routes `series`, `diff` (la table `character_imports` et la
   route `history` existent déjà) : à faire.
6. `api/fdb_adapters.py` + routes `/api/fdb/*` et `/api/characters/<id>/enrichment`
   (après la sonde ForeverDB) : à faire.
7. Front `public/` (routage par hash, navigation à deux barres) : à faire.
   Seul `public/fiche.html` (prototype) existe.
8. Déploiement sur `mydocker` (lire l'état réel d'abord), tests réels en
   conditions de production (inscription, import, ré-import du même perso,
   aller-retour complet, test d'un reset admin sur une copie de la base).

## Hors périmètre (décisions et limites connues)

- Sans ForeverDB (clé absente, quota atteint, API en panne) : pas de
  recommandation d'objet ni de sorts à apprendre, le reste du site fonctionne.
  Pas de prix d'hôtel des ventes, pas d'icônes officielles (les icônes
  ForeverDB ne sont pas recopiées sans vérifier leurs conditions d'usage
  **[à vérifier]**).
- La spécialisation n'est pas déduite des talents : rôles saisis à la main.
- Pas de rattachement automatique à l'API Blizzard : tout passe par l'export.
- Pas de données de banque ou de chemins de vol tant que le joueur n'a pas
  ouvert la banque / un maître de vol en jeu (instantané « périmé » dans
  l'export) : l'afficher avec sa date, sans le présenter comme actuel.
