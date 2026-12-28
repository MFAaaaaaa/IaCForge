# Lock-generation inputs only. Do not inject unused providers into candidate HCL.
terraform {
  required_providers {
    aws        = { source = "hashicorp/aws", version = "= 5.90.0" }
    random     = { source = "hashicorp/random", version = "= 3.9.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "= 2.38.0" }
    helm       = { source = "hashicorp/helm", version = "= 2.17.0" }
  }
}
