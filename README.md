# Wow-Armorie

## Export Excel sans macro

Installe la dépendance du script, puis convertis un export ForeverCharacterExport :

```bash
python -m pip install -r scripts/requirements.txt
python scripts/export_xlsx.py thyphen.txt -o fiche-thyphen-forever.xlsx
```

Le classeur contient une fiche synthèse, les statistiques, l’équipement, les sacs,
la banque, les quêtes, les talents, les compétences, les recettes, les sorts,
les réputations, les auras et le texte brut. Le script accepte aussi les exports
au format plus ancien du parseur du projet.
