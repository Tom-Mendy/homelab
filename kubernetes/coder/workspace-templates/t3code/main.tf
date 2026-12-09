terraform {
  required_providers {
    coder = {
      source  = "coder/coder"
      version = "2.18.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "3.2.1"
    }
  }
}

provider "coder" {
  url = "http://coder.coder.svc.cluster.local"
}
provider "kubernetes" {}

data "coder_workspace" "me" {}
data "coder_workspace_owner" "me" {}

resource "coder_agent" "main" {
  os   = "linux"
  arch = "amd64"

  startup_script = <<-EOT
#!/bin/bash
    set -euo pipefail
    export BUN_INSTALL="$HOME/.bun"
    export PATH="$BUN_INSTALL/bin:$HOME/.local/bin:$PATH"
    # Chromium's user-namespace sandbox is blocked by the container security policy.
    # Keep Kubernetes confinement and use T3's supported container browser mode.
    export T3CODE_SERVER_BROWSER_SANDBOX=0
    # Only downloadable binaries use disposable storage; userdata stays on NFS.
    python3 - <<'PYTHON'
${file("${path.module}/prepare-runtime.py")}
PYTHON
    cat > /tmp/t3code-local/install-tools.sh <<'INSTALLER'
${file("${path.module}/install-tools.sh")}
INSTALLER
    bash /tmp/t3code-local/install-tools.sh
    if ! command -v bun >/dev/null 2>&1; then
      curl -fsSL https://bun.sh/install | bash
    fi
    fj_version='0.6.0'
    if ! command -v fj >/dev/null 2>&1 || [ "$(fj version 2>/dev/null | head -1)" != "fj v$fj_version" ]; then
      fj_tmp="$(mktemp -d)"
      curl -fsSL "https://codeberg.org/forgejo-contrib/forgejo-cli/releases/download/v$fj_version/forgejo-cli-x86_64-linux.tar.gz" -o "$fj_tmp/fj.tar.gz"
      printf '%s  %s\n' 'ea559da5449b6dd7e0dd9f7ea51c906b575696f782edd606b52adcf773602742' "$fj_tmp/fj.tar.gz" | sha256sum -c -
      tar -xzf "$fj_tmp/fj.tar.gz" -C "$fj_tmp" fj
      install -m 0755 "$fj_tmp/fj" "$HOME/.local/bin/fj"
      rm -rf "$fj_tmp"
    fi
    git config --global user.name "t3code"
    git config --global user.email "home@tom-mendy.com"
    git config --global pull.rebase false
    profile_line='export BUN_INSTALL="$HOME/.bun"; export PATH="$BUN_INSTALL/bin:$HOME/.local/bin:$PATH"'
    if ! grep -Fqx "$profile_line" "$HOME/.profile" 2>/dev/null; then
      printf '%s\n' "$profile_line" >> "$HOME/.profile"
    fi
    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    for forgejo_host in forgejo.home.tom-mendy.com forgejo.tom-mendy.com; do
      ssh-keyscan -T 5 -H "$forgejo_host" >> "$HOME/.ssh/known_hosts" 2>/dev/null || true
    done
    sort -u "$HOME/.ssh/known_hosts" -o "$HOME/.ssh/known_hosts"
    chmod 600 "$HOME/.ssh/known_hosts"
    git config --global core.sshCommand "coder gitssh"
    export GIT_SSH_COMMAND="coder gitssh"
    mkdir -p "$HOME/.local/share/t3"
    server_pid="$HOME/.local/share/t3/serve.pid"
    if [ ! -f "$server_pid" ] || ! kill -0 "$(cat "$server_pid")" 2>/dev/null; then
      nohup t3 serve >"$HOME/.local/share/t3/serve.log" 2>&1 &
      echo $! >"$server_pid"
    fi
  EOT

  metadata {
    display_name = "Codex version"
    key          = "codex-version"
    script       = "export PATH=\"$HOME/.local/bin:$PATH\"; codex --version"
    interval     = 300
    timeout      = 5
  }

  metadata {
    display_name = "Bun version"
    key          = "bun-version"
    script       = "export BUN_INSTALL=\"$HOME/.bun\"; export PATH=\"$BUN_INSTALL/bin:$PATH\"; bun --version"
    interval     = 300
    timeout      = 5
  }

  metadata {
    display_name = "GitHub CLI version"
    key          = "gh-version"
    script       = "gh --version | head -1"
    interval     = 300
    timeout      = 5
  }

  metadata {
    display_name = "T3 version"
    key          = "t3-version"
    script       = "export PATH=\"$HOME/.local/bin:$PATH\"; t3 --version"
    interval     = 300
    timeout      = 5
  }

  metadata {
    display_name = "CPU Usage"
    key          = "cpu"
    script       = "coder stat cpu"
    interval     = 10
    timeout      = 1
  }

  metadata {
    display_name = "RAM Usage"
    key          = "memory"
    script       = "coder stat mem"
    interval     = 10
    timeout      = 1
  }
}

resource "coder_script" "t3_update" {
  agent_id     = coder_agent.main.id
  display_name = "Update T3 daily"
  cron         = "CRON_TZ=UTC 0 0 4 * * *"
  script       = <<-EOT
    #!/bin/sh
    set -eu
    export PATH="$HOME/.local/bin:$PATH"
    bash /tmp/t3code-local/install-tools.sh --update t3
  EOT
}

resource "coder_script" "codex_update" {
  agent_id     = coder_agent.main.id
  display_name = "Update Codex daily"
  cron         = "CRON_TZ=UTC 0 10 4 * * *"
  script       = <<-EOT
    #!/bin/bash
    set -euo pipefail
    export PATH="$HOME/.local/bin:$PATH"
    bash /tmp/t3code-local/install-tools.sh --update codex
  EOT
}

resource "coder_script" "opencode_update" {
  agent_id     = coder_agent.main.id
  display_name = "Update OpenCode daily"
  cron         = "CRON_TZ=UTC 0 20 4 * * *"
  script       = <<-EOT
    #!/bin/bash
    set -euo pipefail
    export PATH="$HOME/.local/bin:$PATH"
    bash /tmp/t3code-local/install-tools.sh --update opencode
  EOT
}

resource "kubernetes_persistent_volume_claim_v1" "home" {
  metadata {
    name      = "coder-${data.coder_workspace.me.id}-t3"
    namespace = "coder-workspaces"
    labels = {
      "app.kubernetes.io/name"   = "t3code-workspace"
      "com.coder.workspace.id"   = data.coder_workspace.me.id
      "com.coder.workspace.name" = data.coder_workspace.me.name
      "com.coder.user.id"        = data.coder_workspace_owner.me.id
    }
  }
  wait_until_bound = false
  spec {
    access_modes       = ["ReadWriteOnce"]
    storage_class_name = "nfs-k8s"
    resources {
      requests = { storage = "1Gi" }
    }
  }
}

resource "kubernetes_deployment_v1" "workspace" {
  count            = data.coder_workspace.me.start_count
  wait_for_rollout = false
  depends_on       = [kubernetes_persistent_volume_claim_v1.home]

  metadata {
    name      = "t3-${data.coder_workspace.me.id}"
    namespace = "coder-workspaces"
    labels = {
      "app.kubernetes.io/name" = "t3code-workspace"
      "com.coder.workspace.id" = data.coder_workspace.me.id
    }
  }

  spec {
    replicas = 1
    strategy { type = "Recreate" }
    selector {
      match_labels = { "com.coder.workspace.id" = data.coder_workspace.me.id }
    }
    template {
      metadata {
        labels = {
          "app.kubernetes.io/name" = "t3code-workspace"
          "com.coder.workspace.id" = data.coder_workspace.me.id
        }
      }
      spec {
        # Keep the machine hostname stable when Kubernetes replaces the Pod.
        hostname                         = "t3-${data.coder_workspace.me.id}"
        automount_service_account_token  = false
        termination_grace_period_seconds = 60
        # Native sidecar restores settings before startup and flushes after the
        # application exits. Atomic config-file replacement remains supported.
        init_container {
          name           = "settings-sync"
          image          = "docker.io/library/python:3.14.11-alpine3.25@sha256:7007885d2bc011d23525c64a6215967566b740c187a0a4e40acbee8d988ad624"
          restart_policy = "Always"
          command        = ["python3", "-u", "-c", file("${path.module}/settings-sync.py"), "watch"]
          # Avoid Python interpreter startup under the sidecar CPU quota.
          startup_probe {
            exec {
              command = ["/usr/bin/test", "-f", "/home/coder/.config-sync-ready"]
            }
            period_seconds    = 3
            timeout_seconds   = 5
            failure_threshold = 40
          }
          security_context {
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            run_as_non_root            = true
            capabilities { drop = ["ALL"] }
          }
          resources {
            requests = { cpu = "10m", memory = "32Mi" }
            limits   = { cpu = "100m", memory = "128Mi" }
          }
          volume_mount {
            name       = "home"
            mount_path = "/home/coder"
          }
          volume_mount {
            name       = "settings"
            mount_path = "/settings"
          }
        }
        image_pull_secrets {
          name = "portfolio-registry-auth"
        }
        security_context {
          run_as_user     = 1000
          run_as_group    = 1000
          fs_group        = 1000
          run_as_non_root = true
          seccomp_profile { type = "RuntimeDefault" }
        }
        container {
          name              = "workspace"
          image             = "harbor.home.tom-mendy.com/homelab/t3code-workspace@sha256:46858b365f399685d74c49cb0d191fcb68f82ecccf7203f6fc0c16d511b140e0"
          image_pull_policy = "IfNotPresent"
          command           = ["sh", "-c", coder_agent.main.init_script]
          security_context {
            allow_privilege_escalation = false
            run_as_non_root            = true
            capabilities { drop = ["ALL"] }
          }
          env {
            name  = "CODER_AGENT_TOKEN"
            value = coder_agent.main.token
          }
          env {
            name  = "HOME"
            value = "/home/coder"
          }
          env {
            name  = "T3CODE_SERVER_BROWSER_SANDBOX"
            value = "0"
          }
          env {
            name  = "BUILDAH_ISOLATION"
            value = "chroot"
          }
          resources {
            requests = { cpu = "500m", memory = "2Gi", ephemeral-storage = "1Gi" }
            limits   = { cpu = "2", memory = "6Gi", ephemeral-storage = "20Gi" }
          }
          volume_mount {
            name       = "home"
            mount_path = "/home/coder"
          }
        }
        volume {
          name = "home"
          empty_dir { size_limit = "16Gi" }
        }
        volume {
          name = "settings"
          persistent_volume_claim {
            claim_name = kubernetes_persistent_volume_claim_v1.home.metadata[0].name
          }
        }
      }
    }
  }
}
