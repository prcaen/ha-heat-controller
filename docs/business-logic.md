# Climate Controller — Cahier des besoins fonctionnels et logique métier

## 1. Objet du document

### 1.1 Finalité

Ce document décrit l’intégralité du besoin fonctionnel de **Climate Controller**, une intégration Home Assistant de régulation thermique hybride et multi-pièces.

Il constitue la référence métier pour une réimplémentation complète. Il décrit **ce que le système doit faire**, les règles de décision, les interactions utilisateur, les informations exposées et les comportements attendus dans les cas nominaux comme dans les cas dégradés.

Il ne prescrit ni architecture logicielle, ni structure de code, ni choix techniques de mise en œuvre.

### 1.2 Objectif produit

Le système doit :

- réguler indépendamment la température de plusieurs pièces ;
- utiliser les splits d’une pompe à chaleur lorsque leur usage est pertinent ;
- utiliser une chaudière centrale lorsque les splits ne sont pas autorisés, ne suffisent plus ou sont absents de la pièce ;
- coordonner les pièces reliées à un même compresseur ou groupe extérieur multi-split ;
- appliquer un planning jour/nuit différent en semaine et le week-end ;
- gérer les absences avec ou sans date de retour ;
- anticiper les remontées en température par un préchauffage adapté à chaque pièce ;
- exploiter le surplus de production solaire pour une surchauffe légère et temporisée par hystérésis ;
- assurer le refroidissement des pièces pendant la saison chaude ;
- protéger les équipements contre les cycles trop courts et les fonctionnements anormaux ;
- laisser une action manuelle sur un split temporairement prioritaire sur la régulation automatique, dans les limites des sécurités définies ;
- apprendre la vitesse de chauffe de chaque pièce pour améliorer le préchauffage ;
- exposer les commandes, réglages, états et diagnostics nécessaires à l’utilisateur.

### 1.3 Périmètre fonctionnel

Le besoin couvre :

1. la configuration fonctionnelle de l’installation ;
2. les pièces, les splits, la chaudière, les ventilateurs et les groupes de compression ;
3. les modes jour, nuit et absence ;
4. les saisons de chauffage et de refroidissement ;
5. les consignes et leur résolution entre pièces ;
6. les décisions de chauffage et de refroidissement pièce par pièce ;
7. la demande chaudière et les relais entre sources ;
8. le préchauffage et l’apprentissage ;
9. le surplus solaire ;
10. les sécurités, overrides manuels et indisponibilités de capteurs ;
11. les commandes et indicateurs exposés à l’utilisateur ;
12. les notifications et le journal des événements ;
13. la persistance des états ;
14. les scénarios de validation fonctionnelle.

### 1.4 Conventions rédactionnelles

- **DOIT** indique une exigence obligatoire.
- **NE DOIT PAS** indique une interdiction.
- **PEUT** indique un comportement optionnel ou une possibilité offerte à l’utilisateur.
- Une consigne est exprimée en degrés Celsius.
- Une puissance est exprimée en watts.
- Une durée est exprimée dans l’unité indiquée dans les tables de paramètres.
- Sauf indication contraire, une comparaison avec un seuil suit exactement l’opérateur indiqué : « strictement inférieur » exclut l’égalité, tandis que « inférieur ou égal » l’inclut.

---

## 2. Définitions métier

| Terme | Définition |
|---|---|
| Split | Unité intérieure de pompe à chaleur associée à une pièce. Une pièce peut posséder plusieurs splits. |
| PAC | Pompe à chaleur. Dans ce document, autoriser la PAC signifie autoriser tout ou partie des splits des pièces. |
| Chaudière | Source de chauffage centrale pilotée par une consigne de température. |
| Pièce thermostat | Unique pièce déclarée comme référence pour la chaudière et le thermostat virtuel. |
| Pièce avec splits | Pièce à laquelle au moins un interrupteur de puissance de split est associé. |
| Pièce sans splits | Pièce dont le chauffage ne peut être assuré que par la chaudière. Elle est automatiquement une pièce déclencheuse. |
| Pièce déclencheuse | Pièce sans splits capable de demander directement le chauffage par la chaudière. |
| Consigne de base | Consigne propre à une pièce ou héritée d’une pièce suivie, avant application du mode, du bonus solaire ou du plancher hors gel. |
| Consigne effective | Consigne réellement utilisée pour évaluer le besoin de la pièce après application de toutes les règles. |
| Mode jour | Période de confort définie par le planning hebdomadaire. |
| Mode nuit | Période hors plage jour et hors absence. |
| Mode absence | Mode prioritaire sur le planning, avec consigne d’absence et retour manuel ou planifié. |
| Préchauffage | Anticipation d’une période de confort ou d’un retour d’absence. |
| Saison de refroidissement | État mémorisé dans lequel les splits peuvent refroidir les pièces. |
| Bonus solaire | Majoration temporaire de la consigne de chauffage des pièces avec splits lorsque le surplus solaire est suffisant. |
| Override manuel | Période pendant laquelle une pièce n’est plus pilotée automatiquement après une action manuelle détectée sur ses splits. |
| Blocage temporisé | Interdiction manuelle et temporaire d’utiliser les splits d’une pièce. |
| Demande chaudière | Besoin mémorisé de solliciter la chaudière, provenant d’une pièce déclencheuse ou d’un split en défaut de progression. |
| Relais chaudière | Prise en charge par la chaudière d’une pièce dont les splits ne progressent pas suffisamment. |
| Cycle coopératif | Fonctionnement d’une pièce qui rejoint le cycle d’une autre pièce partageant le même groupe de compression. |
| Pièce tenue | Pièce qui rejoint un cycle coopératif sans être la demandeuse initiale. |

---

## 3. Configuration fonctionnelle

### 3.1 Éléments globaux

| Élément | Obligatoire | Rôle métier |
|---|---:|---|
| Capteur de température extérieure | Oui | Détermine l’autorisation de chauffer par la PAC et les transitions de saison de refroidissement. |
| Capteur de puissance de production solaire | Oui | Alimente le calcul de production et de surplus solaire. |
| Capteur de puissance de consommation du logement | Non | Permet de calculer le surplus réel : production moins consommation. |
| Thermostat de la chaudière | Oui | Reçoit les consignes de repos, de confort ou de demande. |
| Ventilateurs accessoires globaux | Non | Suivent l’autorisation globale d’utiliser la PAC selon les règles de la section 12. |
| Entité météo | Non | Ajuste la durée de préchauffage selon les prévisions de température extérieure. |
| Service de notification | Non | Permet l’envoi des notifications push. |
| Cible de notification | Non | Précise le destinataire du service de notification. |

### 3.2 Pièces

Au moins une pièce DOIT être configurée.

**Exactement une pièce DOIT être désignée comme pièce thermostat.** Une configuration sans pièce thermostat ou avec plusieurs pièces thermostat est invalide.

| Propriété d’une pièce | Règle |
|---|---|
| Nom | Obligatoire et lisible par l’utilisateur. |
| Capteur de température | Obligatoire. |
| Consigne de chauffage jour | Obligatoire si la pièce ne suit pas une autre pièce. Plage de 5 à 30 °C, par pas de 0,5 °C. |
| Pièce suivie | Facultative. Permet d’hériter de la consigne d’une autre pièce. |
| Consigne de refroidissement | Facultative. Plage de 16 à 30 °C, par pas de 0,5 °C. |
| Pièce thermostat | Exactement une pièce de l’installation doit avoir ce rôle. |
| Interrupteurs de puissance des splits | Facultatifs, plusieurs possibles. Leur présence définit une pièce avec splits. |
| Entités climatiques des splits | Au moins une est requise lorsqu’un interrupteur de split est configuré. |
| Ventilateurs des splits | Facultatifs, plusieurs possibles. |
| Présélection de ventilation | Valeur propre à la pièce ou héritage du réglage global. Héritage par défaut. |
| Préchauffage par la PAC | Facultatif, désactivé par défaut. Autorise les splits de cette pièce pendant son préchauffage. |
| Capteurs d’ouverture | Facultatifs, plusieurs possibles. Tout capteur à l’état « ouvert » signale une fenêtre ouverte. |
| Groupe de compression | Facultatif. Identifie le groupe extérieur auquel les splits de la pièce sont rattachés. |

Une pièce est considérée comme ayant des splits uniquement lorsqu’au moins un interrupteur de puissance lui est associé. Des entités climatiques ou des ventilateurs sans interrupteur associé ne suffisent pas à lui donner ce statut.

### 3.3 Groupes de compression

Un groupe de compression représente un groupe extérieur commun à plusieurs pièces.

- Chaque groupe DOIT avoir un nom.
- Une pièce PEUT être rattachée à un groupe.
- Plusieurs pièces PEUVENT partager le même groupe.
- Les pièces d’un même groupe PEUVENT coopérer selon les règles de la section 11.
- La suppression d’un groupe DOIT laisser les pièces concernées utilisables sans coopération de groupe, plutôt que de les rendre invalides.

### 3.4 Résolution des consignes entre pièces

Pour le chauffage :

1. la consigne propre à la pièce est prioritaire ;
2. à défaut, la pièce hérite de la consigne de la pièce suivie ;
3. la résolution PEUT traverser une chaîne de pièces suivies, dans la limite de trois relations successives ;
4. si aucune consigne ne peut être résolue, la pièce n’est pas pilotable automatiquement.

Pour le refroidissement :

1. la consigne de froid propre à la pièce est prioritaire ;
2. à défaut, elle hérite de celle de la pièce suivie, dans la limite de trois relations successives ;
3. à défaut de consigne résolue, la consigne globale de froid est utilisée.

Une référence vers une pièce inexistante ne DOIT PAS fournir de consigne implicite pour le chauffage.

### 3.5 Modification des réglages

- Les consignes, seuils, durées et plannings modifiables par l’utilisateur DOIVENT être persistants.
- Leur modification DOIT être prise en compte lors de la réévaluation suivante, sans nécessiter une reconstruction de l’installation.
- Les modifications structurelles des pièces ou des groupes DOIVENT être prises en compte après réinitialisation de la configuration concernée.
- Une modification de consigne d’une pièce suivie DOIT se propager aux pièces qui en héritent.

---

## 4. Paramètres et valeurs par défaut

### 4.1 Consignes et seuils

| Paramètre | Défaut | Plage | Pas | Signification |
|---|---:|---:|---:|---|
| Consigne nuit | 16 °C | 5 à 30 °C | 0,5 °C | Consigne globale hors période jour et hors absence. |
| Consigne absence | 12 °C | 5 à 30 °C | 0,5 °C | Consigne globale pendant l’absence. |
| Consigne de repos chaudière | 12 °C | 5 à 30 °C | 0,5 °C | Consigne lorsque la chaudière ne doit pas répondre à un besoin. |
| Consigne hors gel | 7 °C | 3 à 15 °C | 0,5 °C | Plancher appliqué aux consignes de chauffage et seuil de l’indicateur hors gel. |
| Seuil extérieur chauffage PAC | 3 °C | −5 à 10 °C | 0,5 °C | Température extérieure minimale autorisant la PAC en automatique. |
| Seuil extérieur de refroidissement | 26 °C | 15 à 40 °C | 0,5 °C | Seuil d’entrée en saison de refroidissement. |
| Consigne globale de froid | 26 °C | 16 à 30 °C | 0,5 °C | Consigne de froid par défaut, la nuit et en absence. |
| Hystérésis | 0,3 °C | 0 à 5 °C | 0,1 °C | Bande morte commune aux régulations et transitions de saison. |
| Décalage de consigne des splits | 2 °C | 0 à 10 °C | 0,5 °C | Écart entre consigne de pièce et consigne envoyée au split. |
| Bonus solaire | 0,5 °C | 0 à 3 °C | 0,5 °C | Majoration de consigne lors du bonus solaire. |

### 4.2 Solaire, durées et planification

| Paramètre | Défaut | Plage | Pas | Signification |
|---|---:|---:|---:|---|
| Seuil de production solaire | 500 W | 0 à 20 000 W | 50 W | Utilisé lorsqu’aucun capteur de consommation n’est configuré. |
| Seuil de surplus solaire | 500 W | 0 à 20 000 W | 50 W | Utilisé lorsque la consommation est mesurée. |
| Durée maximale d’absence avec PAC | 12 h | 0 à 72 h | 1 h | Autorise la PAC pendant une absence dont le retour est plus proche que cette limite. Zéro désactive cette possibilité. |
| Délai avant relais chaudière | 120 min | 10 à 480 min | 5 min | Durée sans progression suffisante avant déclaration d’un split défaillant. |
| Durée minimale de cycle | 30 min | 5 à 120 min | 1 min | Temps minimal entre changements d’état non forcés et transitions de la demande chaudière. |
| Préchauffage initial | 60 min | 0 à 480 min | 5 min | Durée utilisée tant qu’une vitesse de chauffe exploitable n’est pas apprise. |
| Préchauffage maximal | 180 min | 0 à 480 min | 5 min | Plafond de la durée calculée ou initiale. |
| Override manuel | 180 min | 0 à 720 min | 5 min | Durée pendant laquelle une pièce modifiée manuellement n’est plus pilotée. Zéro désactive l’override. |
| Début jour semaine | 07:00 | — | — | Du lundi au vendredi. |
| Fin jour semaine | 22:00 | — | — | Du lundi au vendredi. |
| Début jour week-end | 07:00 | — | — | Samedi et dimanche. |
| Fin jour week-end | 22:00 | — | — | Samedi et dimanche. |
| Heure quotidienne de retour | 18:00 | — | — | Échéance de repli lorsqu’aucune date de retour n’est saisie. |
| Présélection globale des ventilateurs | Auto | Bas, moyen, haut, auto | — | Valeur héritée par les pièces sans présélection propre. |
| Notifications activées | Oui | Oui/non | — | Active ou désactive les notifications push, sans désactiver le journal. |

### 4.3 Règles fixes

| Règle | Valeur |
|---|---:|
| Réévaluation périodique | Au moins une fois par minute |
| Réévaluation sur changement | Après tout changement pertinent d’une entrée surveillée ou d’une commande utilisateur |
| Confirmation de mise sous tension d’un split | 20 secondes maximum |
| Délai avant de déclarer une commande sans réponse | 2 minutes |
| Délai de redémarrage après fermeture des fenêtres | 1 minute |
| Durée d’un blocage temporisé des splits | 60 minutes |
| Bande basse de production sans capteur de consommation | 100 W sous le seuil de production |
| Progression minimale prise en compte pour le relais chaudière | 0,2 °C |
| Durée minimale d’une session retenue pour l’apprentissage | 20 minutes |
| Durée maximale d’une session d’apprentissage | 8 heures |
| Élévation minimale retenue pour l’apprentissage | 0,3 °C |
| Poids du nouvel échantillon dans l’apprentissage | 0,3 |
| Vitesse apprise bornée | 0,1 à 5 °C/h |
| Vitesse minimale utilisable pour le préchauffage | Supérieure à 0,05 °C/h |
| Ajustement météo | 3 % par degré d’écart |
| Facteur météo borné | 0,7 à 1,8 |
| Fraîcheur maximale des prévisions utilisées | 30 minutes |
| Délai maximal d’attente d’un service externe | 15 secondes |

---

## 5. Activation et réévaluation

### 5.1 Commande générale

La commande générale « Heating control » active ou désactive la régulation.

Lorsque la régulation est activée :

- les décisions sont calculées pour toute la maison ;
- les commandes physiques sont appliquées selon les priorités définies ;
- les indicateurs calculés sont disponibles.

Lorsque la régulation est désactivée :

- aucune nouvelle décision de régulation NE DOIT être appliquée ;
- **aucune commande NE DOIT être envoyée aux splits, à la chaudière ou aux ventilateurs** ;
- les équipements conservent donc leur dernier état physique ;
- les indicateurs calculés deviennent indisponibles ;
- le thermostat virtuel affiche l’état arrêt.

### 5.2 Fréquence et idempotence

- Une réévaluation DOIT avoir lieu au moins toutes les minutes.
- Tout changement pertinent de température extérieure ou de pièce, de production, de consommation ou d’ouverture DOIT provoquer une réévaluation.
- Toute commande utilisateur ou modification de réglage DOIT également provoquer une réévaluation.
- Les changements d’état des splits sont au minimum pris en compte lors de la réévaluation périodique.
- Un événement survenant pendant une évaluation NE DOIT PAS être perdu : une nouvelle évaluation DOIT suivre.
- Réévaluer sans changement d’entrée NE DOIT PAS provoquer une succession inutile de commandes identiques.
- Les hystérésis et temporisations DOIVENT empêcher les oscillations dues à de petites variations de mesure.

---

## 6. Modes et consignes

### 6.1 Détermination du mode global

Le mode absence est prioritaire sur le planning.

1. Si l’absence est active, le mode global est **absence**.
2. Sinon, si l’instant appartient à la plage jour du jour concerné, le mode est **jour**.
3. Sinon, le mode est **nuit**.

La plage jour utilise les horaires de semaine du lundi au vendredi et ceux du week-end le samedi et dimanche.

- Le début de plage est inclus.
- La fin de plage est exclue.
- Une plage NE DOIT PAS traverser minuit.
- Si le début est supérieur ou égal à la fin, la journée concernée est entièrement en mode nuit.

### 6.2 Consigne effective de chauffage

Hors saison de refroidissement :

- en mode jour, la consigne de base est la consigne jour résolue de la pièce ;
- en mode nuit, la consigne globale nuit remplace la consigne jour de la pièce ;
- en mode absence, la consigne globale absence remplace la consigne jour de la pièce ;
- pendant un préchauffage, la pièce utilise temporairement sa consigne jour ;
- le bonus solaire PEUT majorer la consigne de base selon la section 8 ;
- la consigne effective est ensuite plafonnée inférieurement par la consigne hors gel : elle est égale au maximum entre la consigne calculée et la consigne hors gel.

Le plancher hors gel ne force pas, à lui seul, l’utilisation de la PAC ou de la chaudière et ne modifie pas le planning. Il garantit une consigne minimale et alimente l’indicateur global hors gel.

L’indicateur hors gel est actif lorsqu’au moins une pièce mesure une température inférieure ou égale à la consigne hors gel, hors saison de refroidissement. Il contribue également à l’état global « chauffage » et aux transitions de notification associées, sans constituer à lui seul une commande de chauffe.

### 6.3 Consigne effective de refroidissement

En saison de refroidissement :

- pendant le mode jour, la consigne de froid résolue de la pièce est utilisée ;
- pendant la nuit ou l’absence, la consigne globale de froid est utilisée ;
- il n’y a ni préchauffage, ni bonus solaire, ni plancher hors gel appliqué à la consigne de froid.

---

## 7. Saisons et autorisation des sources

### 7.1 Saison de refroidissement

La saison de refroidissement est un état mémorisé avec hystérésis :

- elle commence lorsque la température extérieure est supérieure ou égale au seuil extérieur de refroidissement ;
- elle se termine lorsque la température extérieure est inférieure ou égale à ce seuil moins l’hystérésis ;
- entre ces deux seuils, elle conserve son état précédent ;
- si le capteur extérieur est indisponible ou inconnu, elle conserve son état précédent.

Pendant cette saison :

- les splits PEUVENT refroidir en mode jour, nuit ou absence ;
- le seuil extérieur de chauffage PAC n’est pas appliqué ;
- la chaudière ne reçoit aucune demande de chauffage, aucun relais pour split défaillant et aucun préchauffage ;
- le bonus solaire n’est pas appliqué ;
- l’apprentissage du préchauffage est suspendu.

### 7.2 Autorisation de la PAC en chauffage

En automatique, la PAC est autorisée par la température extérieure uniquement si :

- la mesure extérieure est valide ;
- elle est supérieure ou égale au seuil extérieur de chauffage PAC.

Une température extérieure indisponible ou inconnue est considérée comme défavorable à la PAC : celle-ci n’est pas autorisée en automatique et la chaudière devient la source de repli.

Le forçage manuel de source modifie cette autorisation comme suit :

- **Automatique** : application du seuil extérieur ;
- **PAC** : le seuil extérieur est neutralisé, mais les contraintes de planning, d’absence, de préchauffage, de sécurité et d’override manuel restent applicables ;
- **Chaudière** : les splits sont interdits par la régulation automatique, sous réserve des priorités de la section 10.

### 7.3 Distinction entre PAC autorisée et PAC prioritaire

Deux notions DOIVENT être distinguées :

1. **PAC autorisée pour la maison** : au moins une situation permet théoriquement à des splits de fonctionner. Cette notion pilote notamment les ventilateurs accessoires globaux.
2. **PAC prioritaire pour la chaudière** : la chaudière doit rester au repos sauf demande explicite. Cette notion détermine la consigne chaudière.

En chauffage, la PAC est prioritaire lorsque la température extérieure le permet et que l’une des conditions suivantes est vraie :

- le mode global est jour ;
- une absence courte autorise la PAC ;
- la pièce thermostat effectue son préchauffage avec ses propres splits.

Le préchauffage PAC d’une pièce autre que la pièce thermostat peut donc autoriser les ventilateurs accessoires sans faire passer la chaudière en logique PAC prioritaire.

---

## 8. Surplus solaire

### 8.1 Calcul du surplus

Lorsque le capteur de consommation est configuré :

- surplus = production − consommation ;
- le bonus s’active lorsque le surplus est supérieur ou égal au seuil de surplus ;
- il se désactive lorsque le surplus est inférieur ou égal à l’opposé du seuil de surplus ;
- entre ces deux seuils, il conserve son état précédent.

Lorsqu’aucun capteur de consommation n’est configuré :

- la production seule est utilisée ;
- le bonus s’active lorsque la production est supérieure ou égale au seuil de production ;
- il se désactive lorsque la production est inférieure ou égale au seuil de production moins 100 W ;
- entre ces deux seuils, il conserve son état précédent.

### 8.2 Mesures indisponibles

- Une production solaire indisponible ou inconnue est **considérée comme égale à 0 W** dans les calculs et dans l’application des seuils.
- Si le capteur de consommation est configuré mais indisponible ou inconnu, le surplus est indéterminé : le bonus conserve son état précédent et il n’y a pas de repli silencieux sur la production seule.
- Si les deux mesures sont disponibles, le surplus affiché est leur différence.

### 8.3 Application effective du bonus

Le bonus majore la consigne de base uniquement si toutes les conditions suivantes sont réunies :

- la saison est une saison de chauffage ;
- la pièce est en mode jour effectif, y compris pendant un préchauffage ;
- la pièce possède des splits ;
- sa consigne de base est connue ;
- le bonus solaire est actif.

Le bonus ne s’applique pas aux pièces sans splits, à la nuit, à l’absence hors préchauffage et à la saison de refroidissement.

L’indicateur global de période solaire reflète l’état mémorisé du bonus, même lorsque celui-ci n’est pas effectivement appliqué à une pièce à cet instant.

### 8.4 Notification

Une notification « surplus solaire utilisé » DOIT être émise au passage du bonus de l’état inactif à l’état actif.

- Elle n’est pas répétée tant que le bonus reste actif.
- Elle PEUT être émise même si le mode ou la saison empêche son application effective à ce moment.
- Elle indique le surplus ou la production disponible et la valeur du bonus.
- La désactivation du bonus ne déclenche pas de notification spécifique.

---

## 9. Absence et préchauffage

### 9.1 Activation et fin de l’absence

L’absence PEUT être activée :

- par la commande manuelle dédiée ;
- en saisissant une date et une heure de retour, ce qui active automatiquement l’absence.

La fin de l’absence est déterminée ainsi :

1. si une date et une heure de retour sont saisies, elles constituent l’échéance ;
2. sinon, la prochaine occurrence de l’heure quotidienne de retour est utilisée : aujourd’hui si elle est encore à venir, demain sinon.

Lorsque l’échéance est atteinte :

- l’absence se termine automatiquement ;
- la date de retour mémorisée est effacée ;
- le planning normal reprend.

Une désactivation manuelle de l’absence efface également la date de retour.

Une échéance déjà dépassée lors de son activation termine l’absence dès la première réévaluation.

### 9.2 PAC pendant une absence courte

En chauffage, les splits PEUVENT maintenir la consigne d’absence lorsque :

- une échéance de retour est déterminée, y compris par l’heure quotidienne de repli ;
- le temps restant avant ce retour est strictement inférieur à la durée maximale d’absence avec PAC ;
- la période de préchauffage maximal précédant le retour n’a pas commencé ;
- la température extérieure autorise la PAC, sauf forçage manuel PAC ;
- aucune sécurité de pièce ne s’y oppose.

Une absence sans date saisie PEUT donc bénéficier de la PAC si la prochaine heure quotidienne de retour est suffisamment proche.

La valeur zéro pour la durée maximale d’absence avec PAC désactive cette autorisation.

Pendant la fenêtre de préchauffage maximal précédant le retour, le maintien d’absence par la PAC est suspendu. Le préchauffage propre d’une pièce reste néanmoins possible selon la section 9.6.

### 9.3 Calcul de la durée de préchauffage

Le préchauffage concerne uniquement le chauffage.

Si la pièce possède :

- une vitesse de chauffe apprise strictement supérieure à 0,05 °C/h ;
- une température actuelle valide ;
- une consigne jour résolue ;

alors la durée de base est :

**durée en minutes = max(0 ; consigne jour − température actuelle) / vitesse apprise × 60.**

Si une prévision météo et une température extérieure de référence sont disponibles, cette durée est multipliée par :

**facteur = 1 + 0,03 × (température extérieure de référence − température prévue).**

Le facteur est borné entre 0,7 et 1,8. Une prévision plus froide allonge donc le préchauffage.

Dans tous les autres cas, la durée initiale de préchauffage est utilisée.

Le résultat final est plafonné par la durée maximale de préchauffage.

### 9.4 Prévisions météo

Lorsque l’entité météo est configurée :

- la température prévue est la moyenne des six prochaines prévisions horaires disponibles ;
- à défaut, la première prévision quotidienne disponible est utilisée ;
- le résultat est réutilisable pendant 30 minutes ;
- en cas d’indisponibilité, d’échec ou de dépassement du délai maximal, aucun ajustement météo n’est appliqué.

### 9.5 Fenêtre de préchauffage

La durée est calculée séparément pour chaque pièce.

- La nuit, le préchauffage commence à : prochain début de période jour − durée de la pièce.
- En absence, il commence à : échéance de retour − durée de la pièce.
- Il se termine à l’instant du début jour ou du retour.
- En mode jour et en saison de refroidissement, aucun préchauffage n’est actif.
- Si aucun prochain début de période jour valide ne peut être déterminé, aucun préchauffage planifié n’est déclenché.

Pendant son préchauffage, une pièce utilise sa consigne jour et son indicateur de préchauffage est actif.

### 9.6 Source de préchauffage

Par défaut, le préchauffage est assuré par la chaudière.

Les splits d’une pièce PEUVENT assurer son préchauffage uniquement si :

- l’option de préchauffage par la PAC est activée pour cette pièce ;
- la PAC est autorisée par la température extérieure ou le forçage manuel ;
- la pièce n’est ni bloquée, ni en override manuel ;
- ses capteurs et sa consigne sont exploitables.

Lorsque la pièce thermostat se préchauffe avec ses splits, la chaudière reste au repos sauf demande explicite.

Lorsque seules d’autres pièces se préchauffent avec leurs splits, la chaudière conserve la charge du préchauffage de la pièce thermostat.

### 9.7 Indicateurs de préchauffage

- Chaque pièce expose le début de son prochain préchauffage lorsqu’il est déterminable.
- La durée globale exposée est la plus grande des durées calculées pour les pièces, exprimée en minutes entières.
- L’état global « préchauffage » est actif si au moins une pièce est en préchauffage.

---

## 10. Priorités et sécurités par pièce

### 10.1 Ordre de priorité

Pour chaque pièce, les règles DOIVENT être appliquées dans l’ordre suivant :

1. **Régulation générale désactivée** : aucune commande physique.
2. **Fenêtre ouverte, délai après fermeture des fenêtres ou blocage temporisé actif** : coupure immédiate et complète des splits de la pièce.
3. **Override manuel actif** : la pièce n’est plus pilotée automatiquement.
4. **PAC non autorisée** : coupure des splits par leurs interrupteurs de puissance.
5. **Température ou consigne inexploitable alors que la PAC est autorisée** : la pièce n’est pas pilotée et ses splits conservent leur état.
6. **Régulation normale** : calcul du besoin, hystérésis et durée minimale de cycle.

Cet ordre signifie notamment :

- une fenêtre ouverte ou un blocage temporisé prime sur un override manuel ;
- un override manuel prime sur la nuit, l’absence, le froid extérieur, le forçage chaudière et l’indisponibilité du capteur de pièce ;
- une coupure due à une fenêtre ou à un blocage est immédiate, même pendant un override manuel.

### 10.2 Fenêtres ouvertes

- Tout capteur d’ouverture à l’état « ouvert » signifie qu’au moins une fenêtre de la pièce est ouverte.
- Un capteur indisponible ou inconnu est considéré comme fermé.
- Tant qu’au moins une fenêtre est ouverte, les splits de la pièce DOIVENT être coupés immédiatement.
- Cette coupure comprend les interrupteurs de puissance, le mode des entités climatiques des splits et leurs ventilateurs.
- La chaudière n’est pas coupée par cette sécurité de pièce.
- Si un split fonctionnait, une notification est émise une fois par épisode d’ouverture.
- Après fermeture de toutes les fenêtres, un délai d’une minute DOIT être respecté avant redémarrage, en plus de la durée minimale de cycle.

### 10.3 Blocage temporisé des splits

Chaque pièce avec splits DOIT offrir une commande « Bloquer les splits pendant 1 heure ».

À chaque activation :

- la fin du blocage est fixée à l’instant présent plus 60 minutes ;
- une nouvelle activation remplace l’échéance précédente par cette nouvelle échéance ;
- les splits en fonctionnement sont coupés immédiatement selon les mêmes modalités qu’une fenêtre ouverte ;
- une notification indique la pièce et l’heure de fin ;
- l’échéance est persistée et DOIT survivre à un redémarrage.

À l’expiration :

- aucun délai supplémentaire d’une minute n’est imposé ;
- la durée minimale de cycle reste applicable avant le redémarrage.

Les pièces sans splits ne proposent pas cette commande.

### 10.4 Override manuel

Un override manuel est détecté lorsqu’un équipement qui avait confirmé une commande du système est ensuite modifié par une action externe :

- changement d’état d’un interrupteur de split ;
- changement de consigne d’une entité climatique ;
- changement de mode de chauffage ou de refroidissement d’une entité climatique.

Règles associées :

- la pièce concernée n’est plus pilotée pendant la durée d’override manuel ;
- la durée court à partir de l’action manuelle et traverse les changements de mode ;
- une notification indique le début de l’override et sa durée ;
- à expiration, la régulation automatique reprend ;
- une valeur de zéro désactive l’override ;
- l’override n’est pas restauré après un redémarrage.

La perte du mode climatique consécutive à une coupure de puissance ne DOIT PAS être interprétée comme une action manuelle. La consigne reste surveillée.

### 10.5 Commande sans réponse

Une commande est considérée sans réponse lorsqu’elle n’a pas été confirmée après un délai de deux minutes.

- Ce cas DOIT être distingué d’une action manuelle ;
- une commande jamais confirmée produit une notification « split ne répond pas », une seule fois par épisode ;
- un équipement qui avait confirmé une commande puis qui change ensuite d’état DOIT déclencher un override manuel ;
- les changements observés pendant le délai initial de deux minutes ne sont pas encore classifiés comme un défaut ou une action manuelle.

---

## 11. Régulation des splits et coopération

### 11.1 Conditions de pilotabilité

Une pièce est pilotable lorsque sa température et sa consigne effective sont toutes deux connues.

Pour plusieurs splits dans une pièce :

- la pièce est considérée comme ayant au moins un split sous tension dès qu’un interrupteur est à l’état marche ;
- un démarrage automatique exige que tous les interrupteurs ont confirmé la mise sous tension ;
- toutes les entités climatiques associées DOIVENT être disponibles avant l’envoi des consignes et modes.

Si une mise sous tension n’est pas confirmée dans les 20 secondes ou si une entité climatique reste indisponible :

- aucune commande climatique supplémentaire n’est envoyée dans cette évaluation ;
- une nouvelle tentative est autorisée à la réévaluation suivante ;
- le défaut est journalisé et peut donner lieu à la notification de non-réponse.

### 11.2 Hystérésis en chauffage

Pour une pièce avec splits, pilotable et autorisée :

- splits arrêtés : le chauffage commence lorsque la température est **strictement inférieure** à consigne effective − hystérésis ;
- splits en marche : le chauffage continue tant que la température est **strictement inférieure** à consigne effective + hystérésis ;
- le chauffage s’arrête lorsque la température atteint ou dépasse consigne effective + hystérésis.

### 11.3 Hystérésis en refroidissement

Pour une pièce avec splits, pilotable et autorisée :

- splits arrêtés : le refroidissement commence lorsque la température est **strictement supérieure** à consigne effective + hystérésis ;
- splits en marche : le refroidissement continue tant que la température est **strictement supérieure** à consigne effective − hystérésis ;
- le refroidissement s’arrête lorsque la température atteint ou descend sous consigne effective − hystérésis.

### 11.4 Durée minimale de cycle

- Tout changement d’état non forcé d’un split DOIT attendre que la durée minimale de cycle se soit écoulée depuis le dernier changement observé de ses interrupteurs.
- Les arrêts forcés liés à la nuit, à l’absence, au froid extérieur ou au forçage chaudière sont immédiats.
- Les coupures pour fenêtre ou blocage temporisé sont immédiates et priment sur cette temporisation.
- Les redémarrages restent soumis à la durée minimale de cycle.

### 11.5 Consignes envoyées aux splits

Hors coopération :

- en chauffage : consigne du split = consigne effective de la pièce + décalage de consigne ;
- en refroidissement : consigne du split = consigne effective de la pièce − décalage de consigne.

Pendant un cycle coopératif où la pièce est tenue :

- en chauffage : consigne du split = température actuelle de la pièce + décalage ;
- en refroidissement : consigne du split = température actuelle de la pièce − décalage.

Chaque consigne DOIT être adaptée aux limites minimales, maximales et au pas acceptés par l’équipement. L’arrondi se fait au pas le plus proche, avec arrondi vers le haut en cas d’égalité.

Un arrêt normal se fait par les interrupteurs de puissance. Il ne modifie pas le mode climatique du split. Seules les coupures de sécurité fenêtre/blocage imposent également le mode arrêt aux entités climatiques.

### 11.6 Ventilateurs des splits

- La présélection propre à la pièce est appliquée si elle est définie.
- Sinon, la présélection globale est appliquée.
- La présélection est réappliquée à chaque démarrage.
- L’orientation du balayage n’est pas pilotée par le système et reste réglée manuellement sur les splits.

### 11.7 Coopération sur groupe de compression

Lorsque plusieurs pièces partagent un groupe :

1. Une pièce dont le besoin dépasse la bande d’hystérésis est une demandeuse authentique.
2. Tant qu’une demandeuse authentique occupe le groupe, une autre pièce du groupe PEUT rejoindre le cycle si elle se trouve dans la bande d’hystérésis.
3. La pièce rejointe est « tenue » : elle utilise sa température actuelle pour calculer la consigne de ses splits.
4. Une pièce tenue qui sort de la bande devient elle-même une demandeuse authentique.
5. Lorsque plus aucune demandeuse authentique n’occupe le groupe, les pièces tenues s’arrêtent avec le cycle, sous réserve de la durée minimale de cycle.

Ne PEUVENT PAS rejoindre un cycle coopératif :

- une pièce avec fenêtre ouverte ou blocage actif ;
- une pièce en override manuel ;
- une pièce sans température ou consigne exploitable ;
- une pièce dont les splits ne sont pas autorisés ;
- une pièce dont la durée minimale de cycle n’est pas écoulée.

La coopération s’applique lorsque les splits sont autorisés, en chauffage comme en refroidissement.

---

## 12. Chaudière, demande et relais

### 12.1 Pièces déclencheuses

- Une pièce sans splits est automatiquement une pièce déclencheuse.
- Une pièce avec splits ne demande pas directement la chaudière sur la base de sa température.
- Une pièce avec splits ne peut solliciter la chaudière que par le mécanisme de relais pour défaut de progression.

En chauffage, une pièce déclencheuse est trop froide lorsque :

- elle est pilotable ;
- sa température est strictement inférieure à consigne effective − hystérésis.

### 12.2 Mémorisation et libération de la demande

La demande provenant des pièces déclencheuses est mémorisée :

- elle s’active dès qu’au moins une pièce déclencheuse mesurable est trop froide ;
- elle ne peut être libérée que lorsque toutes les pièces déclencheuses mesurables ont atteint ou dépassé consigne effective + hystérésis ;
- sa libération est soumise à la durée minimale de cycle.

**Les pièces dont le capteur est indisponible sont exclues du calcul de libération et ne bloquent pas celle-ci.** Cette exclusion s’applique même si toutes les pièces déclencheuses sont indisponibles. Si aucune mesure disponible ne justifie encore la demande et que la temporisation est écoulée, la demande peut être libérée.

En saison de refroidissement, toute demande chaudière de chauffage est annulée.

### 12.3 Temporisation de la demande globale

La demande globale combine la demande des pièces déclencheuses et les relais pour splits défaillants.

- Après une transition de la demande globale, toute transition contraire est maintenue en attente jusqu’à l’expiration de la durée minimale de cycle.
- Cette temporisation protège à la fois le temps minimal de marche et le temps minimal d’arrêt.
- La demande initiale PEUT être immédiatement active si aucune temporisation n’est en cours.

### 12.4 Détection d’un split défaillant

Le relais chaudière est étudié pour une pièce lorsque :

- ses splits sont autorisés et demandés ;
- sa température et sa consigne sont connues ;
- sa température est inférieure à sa consigne.

Pendant cette période :

- la meilleure température observée et son horodatage sont suivis ;
- toute amélioration strictement supérieure à 0,2 °C réinitialise la référence de progression ;
- si aucune progression suffisante n’est observée pendant le délai avant relais et que la température reste strictement inférieure à consigne − hystérésis, le relais chaudière est déclaré ;
- une notification est émise une fois par épisode de relais ;
- le relais est annulé lorsque le split s’arrête, que la PAC n’est plus autorisée, que la température ou la consigne devient inexploitable, ou que la condition de besoin disparaît.

La demande de relais mémorisée est prise en compte dans l’évaluation chaudière suivante.

### 12.5 Consigne de la chaudière

La consigne normale est la consigne effective de l’unique pièce thermostat.

La consigne de demande est la plus élevée des consignes effectives connues de toutes les pièces.

| Situation | Consigne chaudière attendue |
|---|---|
| PAC prioritaire, sans demande | Consigne de repos |
| PAC prioritaire, avec demande | Consigne de demande |
| PAC non prioritaire, sans demande | Consigne normale de la pièce thermostat |
| PAC non prioritaire, avec demande | Consigne de demande |
| Saison de refroidissement, PAC autorisée | Consigne de repos ; aucune demande de chauffage |
| Saison de refroidissement, chaudière forcée | PAC interdite ; la chaudière reçoit la consigne normale calculée pour la pièce thermostat |

Le mode de fonctionnement de la chaudière NE DOIT PAS être modifié par la régulation hybride. Seule sa consigne est pilotée. Un mode choisi manuellement, y compris l’arrêt, DOIT être respecté.

Si le thermostat de la chaudière est indisponible, aucune commande ne lui est envoyée et une tentative ultérieure reste possible.

### 12.6 Ventilateurs accessoires globaux

Les ventilateurs accessoires globaux :

- sont allumés lorsque la PAC est autorisée pour la maison, même si aucun split ne chauffe ou ne refroidit effectivement ;
- sont éteints lorsque la PAC n’est pas autorisée pour la maison ;
- ne tiennent pas compte de l’état individuel des splits en override manuel.

---

## 13. Apprentissage de la vitesse de chauffe

### 13.1 Session observable

L’apprentissage concerne le chauffage, pas le refroidissement.

Une session commence pour une pièce lorsque :

- la pièce est pilotable ;
- ses splits sont sous tension ou la chaudière indique qu’elle chauffe ;
- sa température est inférieure à sa consigne effective.

La session mémorise :

- l’instant et la température de début ;
- le dernier instant et la dernière température observés ;
- la température extérieure au début, si elle est disponible.

Lorsque la chaudière chauffe, chaque pièce pilotable encore sous sa consigne PEUT apprendre de cette session globale, sans devoir émettre elle-même une demande chaudière.

La session se termine lorsque les conditions ne sont plus réunies ou lorsque sa durée dépasse huit heures.

### 13.2 Échantillon retenu

Une session terminée est ignorée si :

- elle a duré moins de 20 minutes ;
- l’élévation de température est inférieure à 0,3 °C.

Sinon :

- la vitesse échantillon est égale à l’élévation divisée par la durée en heures ;
- elle est bornée entre 0,1 et 5 °C/h.

### 13.3 Mise à jour de la vitesse apprise

- Pour la première session retenue, la vitesse apprise est égale à la vitesse échantillon.
- Ensuite, nouvelle vitesse = 70 % de l’ancienne vitesse + 30 % de la vitesse échantillon.

La température extérieure de référence suit la même moyenne pondérée lorsqu’une mesure extérieure est disponible :

- première référence = température extérieure de la session ;
- ensuite, nouvelle référence = 70 % de l’ancienne référence + 30 % de la température de la nouvelle session.

La vitesse apprise et la température extérieure de référence DOIVENT être persistées par pièce.

---

## 14. Commandes et informations exposées

### 14.1 Commandes globales

| Commande | Comportement attendu |
|---|---|
| Heating control | Active ou désactive la régulation selon la section 5. |
| Mode absence | Active ou désactive l’absence ; la désactivation efface le retour daté. |
| Retour d’absence | La saisie d’une date et heure active l’absence et fixe son échéance. |
| Source forcée | Automatique, PAC ou chaudière selon la section 7. |
| Notifications | Active ou désactive les notifications push. |
| Réglages | Modifient les paramètres de la section 4 et sont persistants. |

### 14.2 Thermostat virtuel

Le thermostat virtuel représente l’unique pièce thermostat.

Il DOIT exposer :

- la température mesurée de cette pièce ;
- la consigne effective globale courante ;
- l’état marche/arrêt de la régulation générale ;
- le mode chaud ou froid selon la saison ;
- l’action en cours : inactif, chauffage ou refroidissement.

Les boutons +/− modifient :

- en chauffage, pendant le jour ou le préchauffage : la consigne jour de la pièce thermostat ;
- en chauffage, pendant la nuit : la consigne globale nuit ;
- en chauffage, pendant l’absence : la consigne globale absence ;
- en refroidissement, pendant le jour : la consigne de froid de la pièce thermostat ;
- en refroidissement, pendant la nuit ou l’absence : la consigne globale de froid.

Les valeurs sont bornées entre 5 et 30 °C et arrondies au pas de 0,5 °C.

Une modification de la consigne de la pièce thermostat est persistée et propagée aux pièces qui la suivent.

Les commandes marche et arrêt du thermostat virtuel reflètent la commande générale. Choisir « chaud » ou « froid » sur cette carte active seulement la régulation ; cela ne change pas manuellement la saison.

### 14.3 Indicateurs globaux

| Indicateur | États ou contenu |
|---|---|
| Période jour | Actif pendant la plage jour, inactif sinon. |
| Période solaire | Reflète l’état mémorisé du bonus solaire. |
| État thermique global | Inactif, chauffage, refroidissement ou préchauffage. Le préchauffage est prioritaire dans l’affichage. |
| Consigne cible | Consigne effective de la pièce thermostat ; à défaut, consigne globale de froid en saison de refroidissement ou consigne globale nuit sinon. |
| Durée de préchauffage | Plus grande durée calculée parmi les pièces. |
| Source globale | PAC lorsque la PAC est autorisée pour la maison, chaudière sinon. |
| Protection hors gel | Actif si au moins une pièce atteint le seuil hors gel. |
| Mode global | Jour, nuit ou absence. |
| Demande chaudière | Actif lorsque la demande globale mémorisée est active. |
| Détails du mode | Autorisation PAC, saison de refroidissement, demande et consigne chaudière, consigne thermostat, bonus solaire, production, consommation et surplus lorsque calculable. |

L’état thermique global est déterminé dans l’ordre suivant :

1. **préchauffage** si au moins une pièce est en préchauffage ;
2. sinon, **refroidissement** si la saison de refroidissement est active et qu’au moins un split est demandé ;
3. sinon, **chauffage** si la demande chaudière est active, si au moins un split de chauffage est demandé ou si l’indicateur hors gel est actif ;
4. sinon, **inactif**.

Les indicateurs calculés sont indisponibles lorsque la régulation est désactivée ou lorsqu’aucune décision valide n’existe.

### 14.4 Informations par pièce

Chaque pièce DOIT exposer :

- sa source : inactive, splits ou chaudière ;
- sa température, sa consigne et son mode ;
- son état de préchauffage ;
- son état d’override manuel et le temps restant ;
- son état de relais chaudière ;
- la fin de son blocage temporisé, le cas échéant ;
- sa vitesse de chauffe apprise ;
- le début de son prochain préchauffage ;
- sa présélection de ventilation, avec possibilité d’hériter du réglage global.

La source « splits » est affichée lorsque les splits sont demandés pour la pièce. La source « chaudière » est affichée lorsque les splits ne sont pas demandés, que la chaudière chauffe effectivement et que la pièce reste sous sa consigne. Sinon, la source est inactive.

Seules les pièces avec splits exposent la commande de blocage temporisé.

### 14.5 Diagnostics

Un diagnostic téléchargeable DOIT permettre de comprendre une situation de régulation sans accès au code. Il DOIT contenir :

- la configuration et les réglages ;
- la liste et les propriétés des pièces ;
- les commandes et états persistants ;
- la dernière décision globale et les décisions par pièce ;
- les lectures globales disponibles et les températures des pièces dans la dernière décision ;
- les états de demande, de préchauffage, de source et d’absence.

---

## 15. Notifications et journal

### 15.1 Principes

- Les événements importants DOIVENT être inscrits au journal d’activité.
- Les notifications push sont facultatives et dépendent d’un service configuré.
- Le réglage général « Notifications » désactive tous les envois push, pas l’inscription au journal.
- Une cible facultative PEUT préciser le destinataire.
- Un service lent ou en échec NE DOIT PAS bloquer la régulation.
- L’attente d’un service est limitée à 15 secondes.
- Les messages DOIVENT être disponibles en français et en anglais selon la langue de l’instance.

### 15.2 Événements à notifier

| Événement | Déclencheur | Répétition |
|---|---|---|
| Début d’absence | Activation manuelle ou par date de retour | Une fois par activation |
| Fin d’absence | Retour manuel ou échéance atteinte | Une fois par désactivation |
| Début de chauffage | Passage de l’état global sans chauffage à chauffage | Une fois par transition |
| Fin de chauffage | Passage de l’état global chauffage à sans chauffage | Une fois par transition |
| Début de refroidissement | Passage à un besoin global de froid | Une fois par transition |
| Fin de refroidissement | Disparition du besoin global de froid | Une fois par transition |
| Relais chaudière | Split sans progression suffisante | Une fois par épisode |
| Split sans réponse | Commande non confirmée après deux minutes | Une fois par épisode de commande |
| Override manuel | Action externe après confirmation préalable | Une fois par début d’override |
| Surplus solaire | Passage du bonus à actif | Une fois par front montant |
| Fenêtre ouverte | Coupure d’un split en fonctionnement | Une fois par épisode d’ouverture |
| Blocage temporisé | Activation de la commande de blocage | Une fois par activation |

Les notifications de début et de fin de chauffage ou de froid ne sont pas émises pour le simple état initial observé au démarrage ; elles concernent les transitions après la première évaluation.

Le message de début d’absence indique l’échéance effective lorsqu’elle est déterminable. Les messages de chauffage indiquent les pièces concernées, la source et la consigne lorsque ces informations sont disponibles.

---

## 16. Persistance et redémarrage

### 16.1 Éléments à restaurer

Les éléments suivants DOIVENT survivre à un redémarrage :

- état activé ou désactivé de la régulation générale ;
- état du mode absence ;
- date et heure de retour d’absence ;
- source forcée : automatique, PAC ou chaudière ;
- réglages et configuration des pièces et groupes ;
- vitesse de chauffe apprise de chaque pièce ;
- température extérieure de référence associée à l’apprentissage ;
- échéance de tout blocage temporisé des splits encore actif.

### 16.2 Éléments recalculés ou réinitialisés

Les éléments suivants ne sont pas restaurés comme états opérationnels :

- saison de refroidissement mémorisée ;
- état du bonus solaire ;
- demande chaudière et relais en cours ;
- override manuel en cours ;
- session d’apprentissage en cours ;
- temporisations de cycle en cours ;
- dernières commandes et confirmations des équipements.

Ils sont recalculés à partir des mesures disponibles ou repartent de leur état initial.

### 16.3 Reprise après redémarrage

- Une première évaluation DOIT avoir lieu après restauration des états persistants et stabilisation initiale des entités.
- Les états restaurés NE DOIVENT PAS provoquer de notifications de transition simplement parce qu’ils sont restaurés.
- Un blocage temporisé dont l’échéance est dépassée est considéré comme expiré.
- Une absence dont l’échéance est dépassée se termine à la première évaluation.

---

## 17. Comportements dégradés

| Situation | Comportement requis |
|---|---|
| Capteur extérieur indisponible en chauffage automatique | PAC non autorisée ; chaudière utilisée selon les consignes et demandes. |
| Capteur extérieur indisponible en saison de refroidissement | Saison mémorisée conservée. |
| Production solaire indisponible | Production considérée comme 0 W dans les calculs de seuil. |
| Consommation configurée mais indisponible | Bonus solaire conservé dans son état précédent ; aucun repli sur la production seule. |
| Capteur de pièce indisponible alors que PAC autorisée | Pièce non pilotée ; splits conservant leur état. |
| Capteur de pièce indisponible alors que PAC interdite | Splits de la pièce coupés par la régulation automatique, sauf override manuel prioritaire. |
| Capteur de pièce déclencheuse indisponible | Ne peut pas activer la demande ; son indisponibilité ne bloque pas la libération, même si toutes les pièces concernées sont indisponibles. |
| Capteur d’ouverture indisponible | Fenêtre considérée comme fermée. |
| Prévision météo indisponible | Durée de préchauffage sans ajustement météo. |
| Thermostat chaudière indisponible | Aucune commande chaudière ; nouvelle tentative possible ensuite. |
| Interrupteur de split sans confirmation sous 20 secondes | Pas de commande climatique ; journalisation et nouvelle tentative ultérieure. |
| Entité climatique de split indisponible après mise sous tension | Consignes et modes non envoyés ; nouvelle tentative ultérieure. |
| Commande de split non confirmée après deux minutes | Notification de non-réponse une fois, sans la confondre avec un override manuel. |
| Service de notification lent ou en échec | Régulation poursuivie ; échec journalisé. |
| Consigne de pièce impossible à résoudre | Pièce non pilotable automatiquement. |
| Aucune pièce ou nombre incorrect de pièces thermostat | Configuration invalide. |

---

## 18. Scénarios d’acceptation fonctionnelle

Les scénarios suivants constituent le socle minimal de validation. Ils décrivent uniquement le besoin et le résultat attendu.

| ID | Situation | Résultat attendu |
|---|---|---|
| AC-01 | La plage jour commence à 07:00 et il est exactement 07:00 | Le mode jour est actif. |
| AC-02 | La plage jour se termine à 22:00 et il est exactement 22:00 | Le mode nuit est actif. |
| AC-03 | Le début de plage est supérieur ou égal à la fin | La journée est entièrement en mode nuit. |
| AC-04 | Le planning indique jour et l’absence est active | Le mode absence prime. |
| AC-05 | En journée douce, un split est arrêté et la pièce passe sous consigne − hystérésis | Le split démarre, sous réserve du cycle minimal et de la confirmation des équipements. |
| AC-06 | En chauffage, un split actif atteint consigne + hystérésis | Le split s’arrête après prise en compte de la temporisation applicable. |
| AC-07 | En chauffage, un split actif atteint seulement la consigne sans atteindre consigne + hystérésis | Il continue à chauffer. |
| AC-08 | Le capteur extérieur devient indisponible en automatique hors saison de refroidissement | La PAC n’est plus autorisée et la chaudière devient la source de chauffage selon les règles normales. |
| AC-09 | Le forçage PAC est sélectionné la nuit, sans préchauffage ni absence courte | Le seuil extérieur est neutralisé, mais la nuit interdit toujours le démarrage automatique des splits. |
| AC-10 | Le forçage chaudière est sélectionné pendant un override manuel | La pièce en override reste non pilotée ; les autres splits sont coupés. |
| AC-11 | Une pièce sans splits passe sous consigne − hystérésis | Elle active la demande chaudière mémorisée. |
| AC-12 | Une demande chaudière est active et toutes les pièces déclencheuses concernées deviennent indisponibles | Après expiration de la temporisation, leur indisponibilité ne bloque pas la libération si aucune mesure disponible ne justifie la demande. |
| AC-13 | La demande chaudière est active | La consigne chaudière est la plus élevée des consignes effectives connues. |
| AC-14 | La température extérieure atteint le seuil de refroidissement | La saison de refroidissement commence et est mémorisée. |
| AC-15 | La température extérieure se situe dans la bande d’hystérésis de saison | La saison conserve son état précédent. |
| AC-16 | Le capteur extérieur devient indisponible pendant la saison de refroidissement | La saison de refroidissement est conservée. |
| AC-17 | En refroidissement, un split arrêté dépasse consigne + hystérésis | Le refroidissement peut démarrer. |
| AC-18 | En refroidissement, un split actif atteint consigne − hystérésis | Le refroidissement s’arrête selon la temporisation applicable. |
| AC-19 | Avec consommation mesurée, le surplus atteint le seuil positif | Le bonus solaire s’active. |
| AC-20 | Avec consommation mesurée, le surplus repasse dans la bande entre seuil positif et seuil négatif | Le bonus conserve son état. |
| AC-21 | Sans consommation mesurée, la production descend à seuil de production − 100 W | Le bonus solaire se désactive. |
| AC-22 | La production solaire devient indisponible | Elle est traitée comme 0 W dans les règles de seuil. |
| AC-23 | La consommation configurée devient indisponible | Le bonus conserve son état précédent. |
| AC-24 | Le bonus solaire s’active la nuit | La notification de front montant est émise, mais aucune consigne de pièce n’est majorée. |
| AC-25 | Une pièce sans vitesse apprise doit préchauffer | La durée initiale plafonnée par le maximum est utilisée. |
| AC-26 | Une pièce possède une vitesse apprise et une prévision plus froide que la référence | La durée calculée est allongée dans la limite du facteur météo et du plafond. |
| AC-27 | Une pièce dont le préchauffage par PAC n’est pas activé entre en préchauffage | La chaudière assure le préchauffage et ses splits restent arrêtés. |
| AC-28 | La pièce thermostat dont le préchauffage par PAC est activé se préchauffe avec ses splits | Ses splits peuvent chauffer et la chaudière reste au repos sauf demande. |
| AC-29 | Une absence sans date est active et la prochaine heure quotidienne de retour est plus proche que la limite PAC | La PAC peut maintenir la consigne d’absence si les autres conditions sont remplies. |
| AC-30 | Le retour d’absence entre dans la fenêtre de préchauffage maximal | Le maintien d’absence par PAC est suspendu ; le préchauffage suit les options des pièces. |
| AC-31 | Une fenêtre s’ouvre pendant un override manuel avec split en marche | Le split est coupé immédiatement et une notification est émise. |
| AC-32 | Toutes les fenêtres se ferment | Le redémarrage attend une minute et la durée minimale de cycle. |
| AC-33 | Le bouton de blocage est activé | Le blocage court 60 minutes, coupe immédiatement les splits et survit à un redémarrage. |
| AC-34 | Le blocage temporisé expire | Aucun délai d’une minute supplémentaire ne s’ajoute ; le cycle minimal reste applicable. |
| AC-35 | Un split confirmé est modifié manuellement | La pièce entre en override pour la durée configurée. |
| AC-36 | Une commande de split n’est jamais confirmée après deux minutes | Une notification de non-réponse est émise sans déclencher un override manuel. |
| AC-37 | Deux pièces partagent un groupe et la seconde est dans la bande pendant le cycle de la première | La seconde peut rejoindre le cycle comme pièce tenue. |
| AC-38 | Une pièce tenue sort de la bande d’hystérésis | Elle devient demandeuse authentique. |
| AC-39 | Un split ne progresse pas de plus de 0,2 °C pendant le délai de relais tout en restant sous consigne − hystérésis | Le relais chaudière est déclaré et notifié une fois. |
| AC-40 | Une session d’apprentissage dure moins de 20 minutes | Elle est ignorée. |
| AC-41 | Une session valide suit une vitesse déjà apprise | La nouvelle vitesse combine 70 % de l’ancienne et 30 % de l’échantillon. |
| AC-42 | La régulation générale est désactivée avec des splits en marche | Aucune commande physique n’est envoyée et les splits conservent leur état. |
| AC-43 | Les ventilateurs accessoires sont configurés et la PAC est autorisée sans besoin de split | Ils sont allumés. |
| AC-44 | La configuration ne contient aucune pièce thermostat | Elle est refusée comme invalide. |
| AC-45 | La configuration contient deux pièces thermostat | Elle est refusée comme invalide. |
| AC-46 | L’utilisateur augmente la consigne sur le thermostat virtuel pendant la nuit en chauffage | La consigne globale nuit change, pas la consigne jour de la pièce. |
| AC-47 | L’utilisateur modifie la consigne jour de la pièce thermostat | Les pièces qui la suivent héritent de la nouvelle valeur. |
| AC-48 | Un redémarrage survient pendant un override manuel | L’override n’est pas restauré ; les états persistants prévus sont restaurés et la régulation est réévaluée. |

---

## 19. Exigences transverses de validation

Une réimplémentation est fonctionnellement acceptable lorsque :

1. toutes les règles normatives de ce document sont couvertes par des tests ou des démonstrations reproductibles ;
2. les scénarios AC-01 à AC-48 sont validés ;
3. les seuils stricts et inclusifs sont respectés ;
4. les priorités entre sécurités, overrides et régulation automatique sont respectées dans tous les modes ;
5. les changements de paramètres sont pris en compte sans perte des états qui doivent persister ;
6. les indisponibilités de capteurs produisent exactement les comportements dégradés spécifiés ;
7. aucune notification répétitive n’est émise à chaque réévaluation sans transition ;
8. aucune commande identique n’est envoyée inutilement à chaque passage ;
9. les redémarrages restaurent uniquement les états listés comme persistants ;
10. le diagnostic permet d’expliquer chaque décision globale et chaque décision de pièce.
