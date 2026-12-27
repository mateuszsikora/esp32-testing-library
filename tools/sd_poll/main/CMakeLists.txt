idf_component_register(SRCS "main.c"
  PRIV_REQUIRES bt driver esp_driver_sdspi esp_timer nvs_flash sdmmc)
