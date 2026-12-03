# Raket

Service de vente et de commande pour la restauration rapide, avec borne
libre-service, suivi cuisine/comptoir et écran de salle. Une seule installation
de restaurant est prise en charge.

## Prérequis

- Python 3.10 ou plus récent
- `pip`

## Installation

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app init-db
flask --app app create-admin
```

La commande `create-admin` demande un nom d'utilisateur et un mot de passe
(12 caractères minimum) sans définir de mot de passe par défaut.

## Lancement

```sh
export RAKET_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
flask --app app run
```

Ouvrir http://127.0.0.1:5000. La borne est la page d'accueil; l'équipe se
connecte sur `/login`. L'écran de salle est disponible sur `/room`.

Par défaut, SQLite est créé dans `raket.sqlite3`. Pour le déplacer, définir
`RAKET_DATABASE`. Les photos sont limitées à 3 Mo (JPG, PNG, WEBP) et stockées
dans `static/uploads`. Le paiement par carte est une simulation et ne débite
aucune carte.

La borne avertit après 60 secondes d'inactivité puis vide le panier 10 secondes
plus tard si le client ne reprend pas sa commande.

## Données d'exemple

`seed.sql` crée un petit menu de démonstration (burgers, accompagnements,
boissons et un menu composé). Le schéma complet est dans `schema.sql`.

## Tests

```sh
python -m unittest discover -v
```

Les tests couvrent les totaux en centimes, les choix et suppléments de menu,
l'idempotence d'un double envoi, les transitions de statut, la protection des
pages admin et la validation/enregistrement des photos.
