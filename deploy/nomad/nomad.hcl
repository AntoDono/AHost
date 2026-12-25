datacenter = "home"
data_dir   = "/opt/nomad/data"
plugin_dir = "/opt/nomad/plugins"

acl {
  enabled = true
}

client {
  enabled       = true
  gc_max_allocs = 200

  options = {
    "driver.allowlist" = "docker"
  }
}

plugin "docker" {
  config {
    allow_runtimes     = ["runc", "nvidia"]
    image_pull_timeout = "1h"

    gc {
      image_delay = "24h"
    }

    volumes {
      enabled = true
    }
  }
}
