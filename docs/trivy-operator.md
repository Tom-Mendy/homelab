# Trivy Operator on Talos

Flux installs Trivy Operator in `trivy-system` using the pinned
[Aqua Security chart](https://github.com/aquasecurity/helm-charts/releases/tag/trivy-operator-0.38.1).
The operator scans workload images and audits Kubernetes configuration and RBAC
across the cluster. It runs up to two scan jobs at a time. Infrastructure
assessment is disabled to avoid mounting Talos host files. Scan jobs and the built-in Trivy server use
ephemeral storage and the operator stores reports in the Kubernetes API.
The server shares its vulnerability database across scan jobs and avoids
filesystem cache locks when a workload has multiple containers.

After restoring the `talos-bootstrap` Flux source, apply the dedicated
reconciler and verify that the release and reports are present.

```sh
kubectl --context talos-homelab apply -f kubernetes/bootstrap/trivy-operator-reconciler.yaml
flux --context talos-homelab get kustomization trivy-operator
flux --context talos-homelab get helmrelease trivy-operator -n trivy-system
kubectl --context talos-homelab get vulnerabilityreports,configauditreports -A
```
