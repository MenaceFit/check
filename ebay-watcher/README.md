# eBay Watcher

Surveille eBay en continu et t'alerte dès qu'une **nouvelle annonce** correspondant à tes mots-clés est publiée,
sur **plusieurs pays à la fois** (France, Royaume-Uni, Allemagne, Italie, Espagne, États-Unis, Belgique, Pays-Bas,
Autriche, Suisse, Irlande, Pologne, Canada, Australie).

- Interface terminal complète : flux des annonces en direct, gestion des recherches, paramètres
- Fichier `config.toml` lisible et modifiable à la main (mots-clés, pays, prix, mots exclus…)
- Alertes **Discord** et **Telegram** (avec photo, prix, frais de port et lien), plus un bip sonore
- **API officielle eBay** (gratuite, jamais bloquée) avec assistant de configuration, ou lecture des pages sans clé
- Pas de doublons : une annonce visible sur eBay FR et DE ne déclenche qu'une seule alerte
- Mémoire persistante (SQLite) : un redémarrage ne renvoie pas les anciennes annonces

## Démarrage rapide (Windows)

Le mode d'emploi pas à pas est dans **`LISEZ-MOI.txt`**. En résumé :

1. Installe **Python 3.11+** depuis [python.org](https://www.python.org/downloads/) en cochant « Add python.exe to PATH ».
2. Double-clique sur **`4 - Auto-test.bat`** : il installe tout (environ 1 minute) puis vérifie toute la chaîne sur
   ton PC. Tu dois voir 10 coches vertes.
3. Double-clique sur **`2 - Configurer API eBay.bat`** et colle l'App ID et le Cert ID de ton keyset Production
   (voir la section API plus bas).
4. Double-clique sur **`1 - Lancer eBay Watcher.bat`**.

| Raccourci | Commande équivalente |
|---|---|
| `1 - Lancer eBay Watcher.bat` | `run.bat` |
| `2 - Configurer API eBay.bat` | `run.bat setup-api` |
| `3 - Diagnostic connexion eBay.bat` | `run.bat doctor` |
| `4 - Auto-test.bat` | `run.bat selftest` |
| `5 - Tester les notifications.bat` | `run.bat test-notify` |

Sur macOS ou Linux, utilise `bash run.sh` suivi de la commande (`bash run.sh selftest`, `bash run.sh setup-api`…).

## L'interface

```
run.bat           (ou ./run.sh)
```

**Ajouter des mots-clés** : onglet ② Recherches. Tape les mots-clés dans la barre du haut, puis les pays
(`fr uk de`) et éventuellement un prix max, puis **Entrée**. La surveillance démarre aussitôt. Si ces mots-clés sont
déjà surveillés, la recherche existante est réutilisée : elle est réactivée et les pays sont ajoutés, sans doublon.

**Discord / Telegram** : onglet ③ Notifications, boutons **+ Discord** et **+ Telegram**. Chaque formulaire explique
où trouver l'URL du webhook ou le token du bot. Le bouton **Tester** envoie un vrai message, et **Détecter mon
chat_id** trouve tout seul le chat Telegram : il suffit d'avoir écrit une fois au bot. Tu peux ajouter autant de
canaux que tu veux et limiter chacun à certaines recherches. Les boutons Modifier, Tester, Activer/désactiver et
Supprimer sont dans le même onglet.

| Touche | Action |
|---|---|
| `1` `2` `3` `4` | onglets Annonces / Recherches / Notifications / Journal |
| `S` | démarrer / arrêter la surveillance |
| `A` | ajouter une recherche avec toutes les options |
| Entrée / `E` | modifier la recherche sélectionnée (onglet ②) |
| `T` | activer / désactiver une recherche |
| `D` | supprimer une recherche |
| `O` / Entrée | ouvrir l'annonce sélectionnée dans le navigateur (onglet ①) |
| `P` | réglages : intervalle, bip… |
| `K` | clés de l'API officielle eBay (assistant + vérification) |
| `N` | envoyer une notification de test sur tous les canaux actifs |
| `R` | recharger `config.toml` après une modification à la main |
| `Q` | quitter |

Le bas de l'écran montre l'état de chaque cible (recherche × pays) : dernier contrôle, nombre d'annonces lues,
nouvelles trouvées, erreurs éventuelles.

## Le fichier `config.toml`

Chaque recherche est un bloc `[[searches]]` :

```toml
[[searches]]
name = "Switch OLED"
keywords = "nintendo switch oled"        # syntaxe eBay acceptée : -mot, "phrase exacte"
countries = ["fr", "uk", "de"]           # fr uk de it es us be nl at ch ie pl ca au
min_price = 120
max_price = 260
currency = "EUR"                         # devise de min/max, convertie pour chaque pays
exclude = ["boite vide", "coque", "hs"]  # ignore l'annonce si un de ces mots est dans le titre
buying_format = "all"                    # all | bin (achat immédiat) | auction (enchères)
condition = "all"                        # all | new | used
category_id = ""                         # optionnel : n° de catégorie eBay
enabled = true
```

Toutes les options sont commentées dans le fichier généré. Tu peux modifier le fichier pendant que le bot tourne,
puis appuyer sur `R`. Une erreur de syntaxe est signalée et l'ancienne config reste active.

### Notifications

Depuis l'interface : onglet ③ (voir plus haut). Dans le fichier, chaque canal est un bloc
`[[notifications.channels]]` (`type = "discord"` avec `webhook_url`, ou `type = "telegram"` avec `bot_token` et
`chat_id`, plus `searches = [...]` en option). Les anciens réglages `[notifications.discord]` et
`[notifications.telegram]` sont convertis automatiquement.

## Autres commandes

```bash
run.bat search "lego technic 42143" -c fr it es --max-price 400   # recherche ponctuelle, plus récentes en premier
run.bat search "ps5" -c uk --all                                    # affiche aussi ce que les filtres rejettent
run.bat run                                                         # surveillance sans interface (serveur / VPS)
run.bat doctor -c fr uk de -k "iphone"                              # diagnostic réseau + parsing
run.bat add-search "ps5 slim" -c fr uk --max-price 400              # ajouter une recherche
run.bat add-discord "https://discord.com/api/webhooks/…"            # ajouter un webhook (testé avant)
run.bat add-telegram "123456789:AAH…"                               # ajouter un bot (chat_id détecté)
run.bat --config autre.toml                                         # utiliser un autre fichier
run.bat -v run                                                      # journal détaillé dans ebaywatch.log
```

## Fonctionnement et réglages

1. Pour chaque recherche et chaque pays, le bot lit la page de recherche eBay **triée par « Plus récentes »**
   (`_sop=10`), avec les filtres prix, format et état appliqués côté eBay.
2. Au **premier passage**, les annonces déjà en ligne sont mémorisées **sans alerte**. Seules les annonces publiées
   ensuite déclenchent une notification. Pour être alerté aussi des annonces existantes, mets
   `notify_existing_on_start = true`.
3. Chaque annonce jamais vue est revérifiée côté client, car la correspondance d'eBay est lâche : sur eBay.de, l'API
   renvoie pour « nintendo switch » 182 annonces hors sujet sur 200 (interrupteurs, capteurs…). Tous les mots-clés
   doivent être dans le titre, mais la comparaison est **tolérante** : accents, majuscules, tirets et espaces ignorés
   (`PS5` = `PS-5` = `PS 5`, `iPhone15` = `iPhone 15`), noms équivalents reconnus (`PS5` = `PlayStation 5`). La
   syntaxe eBay est comprise : `(ps5, xbox)` = l'un ou l'autre, `-mot` = exclure, `"phrase exacte"`. Le mode est
   réglable par recherche (`title_match` : `all`, `any` ou `off`). Puis : aucun mot exclu, prix dans la fourchette
   après conversion de devise. L'annonce est ensuite notifiée et enregistrée dans `ebaywatch.db`.
4. La section « Résultats correspondant à moins de mots » d'eBay est ignorée : pas de faux positifs.
5. **Rien n'est raté en cas d'afflux** : l'API lit 200 annonces par appel (le maximum, pour le même coût de quota).
   Si toutes les annonces d'une page sont nouvelles, le bot lit automatiquement les pages suivantes (`max_pages`)
   jusqu'à retrouver une annonce connue.
6. **Annonces sponsorisées (lecture des pages uniquement)** : eBay glisse d'anciennes annonces sponsorisées dans ses
   pages, et le badge « Sponsorisé » ne peut pas servir à les repérer (eBay le met dans toutes les cartes). Une
   annonce sans date, inconnue et placée sous au moins `sponsored_guard` (3) annonces connues est donc ignorée. Avec
   l'API, ce filtre ne s'applique pas : les résultats sont datés et strictement chronologiques (vérifié sur 600
   annonces réelles), et une annonce indexée en retard reste bien détectée.
7. **Mises en page eBay** : le bot reconnaît les trois mises en page actuelles d'eBay (`s-card`, `search-evo` en
   déploiement sur .co.uk et .com, et l'ancienne `s-item`). Si eBay renomme ses classes CSS, un mode de secours
   repère les annonces par la structure de la page. Il a été testé en renommant toutes les classes des pages de test.

**Délai de détection, mesuré sur l'API réelle (46 nouvelles annonces, eBay.fr / .co.uk / .de)** : eBay ne rend une
annonce trouvable que **3 à 4,5 minutes après sa création** (minimum 2 min 56, médiane environ 3 min 40). C'est une
limite d'eBay que rien ne peut contourner en passant par sa recherche. Le bot ajoute au plus un intervalle. Le panneau
de détail affiche, pour chaque annonce, le délai réel entre sa publication et l'alerte.

**Intervalle** : 30 à 60 s est le bon compromis, vu les ~3,5 min d'indexation d'eBay. Le bot espace automatiquement ses requêtes :
délai minimal par site, variation aléatoire de ±15 %, 3 requêtes simultanées au maximum. En cas d'erreur, il attend
de plus en plus longtemps avant de réessayer (jusqu'à 30 min si eBay le bloque).

### Si `doctor` affiche « BLOQUÉ (403) » : utilise l'API officielle (5 minutes)

eBay protège ses pages avec un anti-robot (Akamai). Il bloque de plus en plus les programmes qui lisent ses pages,
y compris depuis une connexion internet classique. Le bot ne contourne pas cette protection. La solution fiable
est **l'API officielle d'eBay** : gratuite, prévue pour ça, et jamais bloquée.

1. Va sur [developer.ebay.com](https://developer.ebay.com/) → **Join**. Tu peux te connecter avec ton compte eBay.
   La validation du compte développeur peut prendre un peu de temps (jusqu'à 1 jour ouvré).
2. Menu **Application Keys** → donne un nom à l'application (ex. `ebaywatch`) → **Create a keyset** dans la
   colonne **Production** (pas Sandbox).
3. Si le keyset Production est marqué *disabled* : **Alerts & Notifications** → Production →
   **Marketplace Account Deletion** → coche **Exempted from Marketplace Account Deletion** → raison
   **I do not persist eBay data** → Submit. Le bot ne stocke aucune donnée de compte eBay.
4. Lance `run.bat setup-api` (ou touche **K** dans l'interface) et colle l'**App ID** (Client ID, contient
   `-PRD-`) puis le **Cert ID** (Client Secret).

Le bot vérifie aussitôt les clés auprès d'eBay en lançant une vraie recherche, et ne les enregistre que si elles
fonctionnent. Avec `backend = "auto"` (le réglage par défaut), il utilise l'API dès que les clés sont présentes.

**Quota** : l'API autorise 5 000 appels par jour. Chaque recherche × pays coûte un appel par vérification, et le bot
allonge automatiquement l'intervalle pour ne jamais dépasser le quota :

| Recherches × pays | Intervalle minimal |
|---|---|
| 1 | 19 s |
| 3 | 55 s |
| 6 | 110 s |
| 9 | 164 s |

Pour plus de cibles en temps réel, eBay accorde des quotas plus élevés via son « Application Growth Check ».

## Développement

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest          # 223 tests, ~55 s
```

| Module | Rôle |
|---|---|
| `ebaywatch/parser.py` | analyse des pages eBay : mises en page `s-card`, `search-evo` et `s-item`, plus un mode de secours structurel indépendant des classes CSS |
| `ebaywatch/sources/` | backends `html` (pages eBay) et `api` (Browse API, OAuth avec jeton en cache) |
| `ebaywatch/engine.py` | planification, détection des nouveautés, déduplication, backoff |
| `ebaywatch/store.py` | SQLite (WAL) : annonces vues, baselines, historique |
| `ebaywatch/notifiers/` | Discord, Telegram, file d'envoi avec reprise automatique (gère les limites de débit 429) |
| `ebaywatch/tui/` | interface Textual |
| `tests/` | tests unitaires, intégration bout en bout sur un vrai serveur HTTP local (faux eBay + faux Discord/Telegram), test de charge, tests de l'interface pilotée au clavier |

> Utilise cet outil de manière raisonnable : les conditions d'utilisation d'eBay encadrent l'accès automatisé.
> L'API officielle est la voie prévue par eBay pour ce besoin.
