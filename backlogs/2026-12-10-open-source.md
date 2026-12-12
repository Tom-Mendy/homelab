# Migration vers une infrastructure 100 % open source

## Objectif et philosophie

Je souhaite faire évoluer mon infrastructure Kubernetes vers une stack entièrement open source, en évitant les logiciels qui reposent sur un modèle économique open core.

Même si ces logiciels sont gratuits et self-hosted, certaines fonctionnalités restent réservées à des éditions Enterprise et nécessitent l'achat d'une licence. Je ne souhaite pas me retrouver limité dans l'utilisation de ma propre infrastructure par des restrictions commerciales ou des fonctionnalités placées derrière un paywall.

Je ne suis pas opposé à la commercialisation de services d'hébergement, de support ou d'accompagnement autour d'un logiciel open source. En revanche, je souhaite pouvoir exploiter l'intégralité des fonctionnalités d'un logiciel lorsque je l'héberge moi-même.

Mes principaux critères de sélection sont donc :

- Une licence réellement open source.
- L'intégralité des fonctionnalités accessible sans licence commerciale.
- Une indépendance vis-à-vis des services SaaS.
- La liberté d'utiliser, de modifier et de déployer le logiciel.
- Une bonne intégration avec Kubernetes et les pratiques GitOps.
- Une gouvernance communautaire, idéalement portée par une fondation indépendante.
- La maîtrise de mes données, de mes identités et de mes secrets.

## Choix technologiques

| Besoin                               | Solution actuelle | Solution retenue |
| ------------------------------------ | ----------------- | ---------------- |
| Gestion des secrets                  | Infisical         | OpenBao          |
| Gestion des identités et SSO         | Authentik         | Kanidm           |
| Proxy d'authentification             | Authentik         | OAuth2 Proxy     |
| Identités des workloads et agents IA | —                 | SPIFFE/SPIRE     |

### Infisical → OpenBao

Je souhaite remplacer Infisical, car certaines de ses fonctionnalités sont réservées à des offres payantes.

OpenBao constitue une alternative entièrement open source sous licence MPL-2.0, avec une gouvernance communautaire. Il permet notamment de centraliser les secrets, de générer des identifiants dynamiques, de gérer les politiques d'accès et de s'intégrer à Kubernetes.

Ce choix me permet de conserver la maîtrise de mon infrastructure de gestion des secrets sans dépendre d'une licence Enterprise.

[OpenBao migration runbook](../docs/openbao-migration.md)

### Authentik → Kanidm + OAuth2 Proxy

Je souhaite remplacer Authentik pour les mêmes raisons. En voulant intégrer un agent IA à mon infrastructure, je me suis retrouvé confronté à des fonctionnalités nécessitant une licence Enterprise.

J'ai retenu Kanidm pour plusieurs raisons :

- Son modèle entièrement open source sous licence MPL-2.0.
- Son architecture moderne développée en Rust.
- Sa légèreté et sa base de données intégrée.
- Sa prise en charge d'OAuth2, d'OpenID Connect et des passkeys.
- Sa capacité à gérer les identités des utilisateurs et des machines Linux.
- Sa pertinence pour mon environnement Kubernetes et NixOS.

OAuth2 Proxy viendra compléter Kanidm afin de protéger les applications qui ne disposent pas nativement d'une intégration OIDC.

[Kanidm migration inventory and runbook](../docs/kanidm-migration.md)

### Identités des agents IA → SPIFFE/SPIRE

Je souhaite également mettre en place une véritable gestion des identités des workloads et des agents IA.

SPIFFE/SPIRE, sous licence Apache-2.0, permettra d'attribuer des identités cryptographiques aux workloads, de limiter l'utilisation d'identifiants permanents et de renforcer la sécurité des communications entre services.

En complément d'OpenBao, cette solution pourra permettre aux agents d'obtenir des accès temporaires et limités aux ressources nécessaires à leurs missions.

La délégation des droits d'un utilisateur humain à un agent IA nécessitera néanmoins des mécanismes d'autorisation complémentaires.

[SPIFFE/SPIRE identities and native agent workloads](../docs/spire-identities.md)

## Architecture cible

| Technologie               | Responsabilité                         | Licence    |
| ------------------------- | -------------------------------------- | ---------- |
| OpenBao                   | Gestion centralisée des secrets        | MPL-2.0    |
| Kanidm                    | Gestion des identités et SSO           | MPL-2.0    |
| OAuth2 Proxy              | Protection des applications            | MIT        |
| SPIFFE/SPIRE              | Identités des workloads et agents IA   | Apache-2.0 |
| External Secrets Operator | Synchronisation des secrets Kubernetes | Apache-2.0 |

## Vision à long terme

Cette démarche ne se limite pas à Infisical et Authentik. Je souhaite progressivement appliquer cette philosophie à l'ensemble de mon infrastructure et privilégier les logiciels entièrement open source plutôt que les solutions open core.

L'objectif n'est pas simplement de réduire les coûts, mais avant tout de garantir mon indépendance technologique, ma souveraineté et ma liberté d'utilisation.

Je ne veux pas découvrir, après avoir investi du temps dans le déploiement et l'intégration d'un logiciel, qu'une fonctionnalité dont j'ai besoin est inaccessible sans souscrire à une licence commerciale.

**Je souhaite que les seules limites de mon infrastructure soient techniques et matérielles, et non des restrictions commerciales imposées par les éditeurs des logiciels que j'héberge.**
