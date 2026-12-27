#pragma once

#ifdef USE_HOST
#include "esphome/components/binary_sensor/binary_sensor.h"
#include "esphome/components/button/button.h"
#include "esphome/components/json/json_util.h"
#include "esphome/components/number/number.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/text_sensor/text_sensor.h"
#include "esphome/core/component.h"

#include <string>
#include <sys/types.h>
#include <vector>

namespace esphome::macos_agent {

class Agent final : public Component {
 public:
  void configure(const char *python, const char *helper, const char *settings, uint32_t inventory_ms, bool live,
                 bool watch);
  void set_update_interval(uint32_t interval) { live_ms_ = interval; }
  void setup() override;
  void loop() override;
  void on_shutdown() override;
  void dump_config() override;
  void request(const char *operation, int value = -1);
  void set_volume(number::Number *volume) { volume_ = volume; }
  void bind(const char *key, sensor::Sensor *sensor, const char *group) { sensors_.push_back({key, sensor, group}); }
  void bind(const char *key, binary_sensor::BinarySensor *sensor, const char *group) {
    flags_.push_back({key, sensor, group});
  }
  void bind(const char *key, text_sensor::TextSensor *sensor, const char *group) {
    texts_.push_back({key, sensor, group});
  }

 protected:
  template<typename T> struct Binding {
    const char *key;
    T *entity;
    std::string group;
  };
  std::vector<Binding<sensor::Sensor>> sensors_;
  std::vector<Binding<binary_sensor::BinarySensor>> flags_;
  std::vector<Binding<text_sensor::TextSensor>> texts_;
  number::Number *volume_{nullptr};
  const char *python_{};
  const char *helper_{};
  const char *settings_{};
  uint32_t live_ms_{};
  uint32_t inventory_ms_{};
  bool live_{false};
  bool live_due_{false};
  bool inventory_due_{true};
  bool inventory_ok_{false};
  bool live_ok_{false};
  struct Job {
    std::string operation;
    int value{-1};
    uint32_t time{};
  };
  Job pending_;
  Job current_;
  struct Child {
    int fd{-1};
    pid_t pid{-1};
    std::string buffer;
    void close();
  };
  Child job_;
  Child watcher_;
  bool watch_{false};
  bool watch_enabled_{false};
  bool watch_ok_{false};
  uint32_t watch_seen_{};
  bool start_(Child &child, const std::string &operation, int value);
  bool read_watch_();
  void update_health_(bool failed);
  void finish_(bool success);
  void publish_(const std::string &group, JsonObject values, bool partial = false);
  void action_status_(bool success, const char *message);
};

class ActionButton final : public button::Button {
 public:
  ActionButton(Agent *parent, const char *operation) : parent_(parent), operation_(operation) {}

 protected:
  void press_action() override { parent_->request(operation_); }
  Agent *parent_;
  const char *operation_;
};

class Volume final : public number::Number {
 public:
  explicit Volume(Agent *parent) : parent_(parent) {}

 protected:
  void control(float value) override;
  Agent *parent_;
};

}  // namespace esphome::macos_agent
#endif
