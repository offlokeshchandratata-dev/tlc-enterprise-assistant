# In-cluster platform components, installed with Helm.

resource "helm_release" "lb_controller" {
  name       = "aws-load-balancer-controller"
  repository = "https://aws.github.io/eks-charts"
  chart      = "aws-load-balancer-controller"
  version    = "1.9.2"
  namespace  = "kube-system"

  values = [yamlencode({
    clusterName = var.cluster_name
    region      = var.region
    vpcId       = var.vpc_id
    serviceAccount = {
      name        = "aws-load-balancer-controller"
      annotations = { "eks.amazonaws.com/role-arn" = var.lb_controller_role_arn }
    }
  })]
}

resource "helm_release" "external_secrets" {
  name             = "external-secrets"
  repository       = "https://charts.external-secrets.io"
  chart            = "external-secrets"
  version          = "0.10.4"
  namespace        = "external-secrets"
  create_namespace = true

  values = [yamlencode({
    serviceAccount = {
      name        = "external-secrets"
      annotations = { "eks.amazonaws.com/role-arn" = var.external_secrets_role_arn }
    }
  })]
}

# ClusterSecretStore used by the app's ExternalSecret (k8s/base/external-secret.yaml).
# Applied through the generic "raw" chart so it is created after the CRDs exist.
resource "helm_release" "secret_store" {
  name       = "aws-secret-store"
  repository = "https://bedag.github.io/helm-charts"
  chart      = "raw"
  version    = "2.0.0"
  namespace  = "external-secrets"
  depends_on = [helm_release.external_secrets]

  values = [yamlencode({
    resources = [{
      apiVersion = "external-secrets.io/v1beta1"
      kind       = "ClusterSecretStore"
      metadata   = { name = "aws-secrets-manager" }
      spec = {
        provider = {
          aws = {
            service = "SecretsManager"
            region  = var.region
            auth = {
              jwt = {
                serviceAccountRef = { name = "external-secrets", namespace = "external-secrets" }
              }
            }
          }
        }
      }
    }]
  })]
}

resource "helm_release" "keda" {
  name             = "keda"
  repository       = "https://kedacore.github.io/charts"
  chart            = "keda"
  version          = "2.15.2"
  namespace        = "keda"
  create_namespace = true
}

resource "helm_release" "metrics_server" {
  name       = "metrics-server"
  repository = "https://kubernetes-sigs.github.io/metrics-server/"
  chart      = "metrics-server"
  version    = "3.12.2"
  namespace  = "kube-system"
}

resource "helm_release" "kube_prometheus" {
  name             = "kube-prometheus-stack"
  repository       = "https://prometheus-community.github.io/helm-charts"
  chart            = "kube-prometheus-stack"
  version          = "65.5.0"
  namespace        = "observability"
  create_namespace = true

  values = [yamlencode({
    prometheus = {
      prometheusSpec = {
        retention                               = "15d"
        serviceMonitorSelectorNilUsesHelmValues = false # pick up the app's ServiceMonitor
      }
    }
    grafana = {
      adminPassword = random_password.grafana.result
      sidecar       = { dashboards = { enabled = true, searchNamespace = "ALL" } }
    }
  })]
}

resource "random_password" "grafana" {
  length  = 32
  special = false
}

module "otel_irsa" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.44"

  role_name = "${var.cluster_name}-otel-collector"
  role_policy_arns = {
    xray = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
  }
  oidc_providers = {
    main = {
      provider_arn               = var.oidc_provider_arn
      namespace_service_accounts = ["observability:otel-collector"]
    }
  }
  tags = var.tags
}

resource "helm_release" "otel_collector" {
  name             = "otel-collector"
  repository       = "https://open-telemetry.github.io/opentelemetry-helm-charts"
  chart            = "opentelemetry-collector"
  version          = "0.108.0"
  namespace        = "observability"
  create_namespace = true
  depends_on       = [helm_release.kube_prometheus]

  values = [yamlencode({
    mode           = "deployment"
    image          = { repository = "otel/opentelemetry-collector-contrib" }
    fullnameOverride = "otel-collector"
    serviceAccount = {
      name        = "otel-collector"
      annotations = { "eks.amazonaws.com/role-arn" = module.otel_irsa.iam_role_arn }
    }
    config = {
      receivers  = { otlp = { protocols = { http = { endpoint = "0.0.0.0:4318" } } } }
      processors = { batch = {}, "attributes/scrub" = { actions = [{ key = "http.request.header.authorization", action = "delete" }] } }
      exporters  = { awsxray = { region = var.region } }
      service = {
        pipelines = {
          traces = { receivers = ["otlp"], processors = ["attributes/scrub", "batch"], exporters = ["awsxray"] }
        }
      }
    }
  })]
}
