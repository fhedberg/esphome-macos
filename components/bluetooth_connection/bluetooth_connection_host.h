#pragma once

#include "esphome/core/defines.h"

#if defined(USE_HOST_BLE) && defined(USE_BLE_GATT_CLIENT)

#include "esphome/components/ble_device_base/ble_gatt_client.h"
#include "esphome/components/json/json_util.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"

#include <cstdint>
#include <vector>

namespace esphome::host_ble {
class HostBLE;
}

namespace esphome::bluetooth_connection {

class HostGattClient final : public Component, public Parented<host_ble::HostBLE> {
 public:
  void setup() override;
  void dump_config() override;
  void set_listener(ble_device_base::GattClientListener *listener) { this->listener_ = listener; }
  int connect(uint64_t address, uint8_t addr_type);
  int gatt_disconnect();
  bool cancel_gatt_disconnect() { return false; }
  int discover_services();
  int read_characteristic(uint16_t handle);
  int write_characteristic(uint16_t handle, const uint8_t *data, uint16_t len, bool response);
  int read_descriptor(uint16_t handle);
  int write_descriptor(uint16_t handle, const uint8_t *data, uint16_t len);
  int notify_characteristic(uint16_t handle, bool enable);
  int pair() { return ble_device_base::GATT_ERR_UNSUPPORTED; }
  int update_connection_params(uint16_t min_interval, uint16_t max_interval, uint16_t latency, uint16_t timeout) {
    return ble_device_base::GATT_ERR_UNSUPPORTED;
  }
  ble_device_base::GattServiceTable get_service_table();
  void release_services();
  void set_connection_type(ble_device_base::ConnectionType connection_type) {}
  void set_relaxed_open(bool relaxed) {}
  void on_bridge_event(JsonObject event);
  void on_bridge_lost();

 protected:
  enum class State : uint8_t { STATE_IDLE, STATE_CONNECTING, STATE_CONNECTED, STATE_DISCONNECTING };
  enum class Operation : uint8_t {
    OPERATION_NONE,
    OPERATION_SERVICES,
    OPERATION_READ,
    OPERATION_WRITE,
    OPERATION_NOTIFY
  };

  void prepare_command_(JsonDocument &command, const char *operation);
  int send_operation_(JsonDocument &command, Operation operation, uint16_t handle);
  int write_(const char *operation, uint16_t handle, const uint8_t *data, uint16_t len, bool response);
  void begin_disconnect_(int reason, int operation_error);
  void finish_connection_(int error);
  void fail_operation_(int error);
  bool parse_services_(JsonVariant value);

  std::vector<ble_device_base::GattService> services_;
  std::vector<ble_device_base::GattCharacteristic> characteristics_;
  std::vector<ble_device_base::GattDescriptor> descriptors_;
  ble_device_base::GattClientListener *listener_{nullptr};
  uint32_t generation_{0};
  int disconnect_reason_{0};
  uint16_t operation_handle_{0};
  uint8_t slot_{0xFF};
  State state_{State::STATE_IDLE};
  Operation operation_{Operation::OPERATION_NONE};
  bool notify_enable_{false};
};

}  // namespace esphome::bluetooth_connection

#endif
