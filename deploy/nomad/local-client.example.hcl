name      = "worker"
bind_addr = "127.0.0.1"

advertise {
  http = "192.0.2.11"
}

client {
  servers                  = ["192.0.2.10"]
  network_interface        = "eth0"
  preferred_address_family = "ipv4"

  reserved {
    cores  = "0"
    memory = 2048
  }
}

plugin "nomad-device-nvidia" {
  config {
    enabled         = true
    ignored_gpu_ids = []
  }
}
