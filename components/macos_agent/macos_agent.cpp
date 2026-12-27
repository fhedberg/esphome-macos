#include "macos_agent.h"
#ifdef USE_HOST
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

#include <cerrno>
#include <cmath>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

namespace esphome::macos_agent {
ESPHOME_LOG_TAG(TAG, "macos_agent");

void Agent::configure(const char *python, const char *helper, const char *settings, uint32_t inventory_ms, bool live,
                      bool watch) {
  python_ = python;
  helper_ = helper;
  settings_ = settings;
  inventory_ms_ = inventory_ms;
  live_ = live;
  watch_enabled_ = watch;
  watch_ = watch;
}

void Agent::dump_config() { ESP_LOGCONFIG(TAG, "macOS agent: live %u ms, inventory %u ms", live_ms_, inventory_ms_); }

void Agent::setup() {
  live_due_ = live_;
  if (live_)
    set_interval(2, live_ms_, [this]() { live_due_ = true; });
}

void Volume::control(float value) {
  if (std::isfinite(value) && value >= 0 && value <= 100)
    parent_->request("volume", static_cast<int>(std::lround(value)));
}

void Agent::request(const char *operation, int value) {
  // Never accumulate a backlog of delayed power or Shortcut requests.
  if (!pending_.operation.empty() && !(pending_.operation == "volume" && value >= 0)) {
    action_status_(false, "Busy, try again");
    return;
  }
  pending_ = {operation, value, millis()};
}

bool Agent::start_(Child &worker, const std::string &operation, int argument) {
  // The helper and all its children run in a separate process group. Only the
  // parent end of the pipe is nonblocking. Nothing waits on ESPHome's API loop.
  int out[2];
  if (pipe(out) != 0)
    return false;
  bool ready = fcntl(out[0], F_SETFL, O_NONBLOCK) == 0 && fcntl(out[0], F_SETFD, FD_CLOEXEC) == 0;
  posix_spawn_file_actions_t actions;
  posix_spawnattr_t attr;
  if (ready && posix_spawn_file_actions_init(&actions) == 0) {
    ready = posix_spawn_file_actions_adddup2(&actions, out[1], STDOUT_FILENO) == 0;
    if (out[1] != STDOUT_FILENO)
      ready = ready && posix_spawn_file_actions_addclose(&actions, out[1]) == 0;
    ready = ready && posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, "/dev/null", O_RDONLY, 0) == 0;
    if (ready && posix_spawnattr_init(&attr) == 0) {
      short flags = POSIX_SPAWN_SETPGROUP;
#ifdef POSIX_SPAWN_CLOEXEC_DEFAULT
      flags |= POSIX_SPAWN_CLOEXEC_DEFAULT;
#endif
      std::string value = std::to_string(argument);
      char *args[] = {const_cast<char *>(python_),
                      const_cast<char *>("-I"),
                      const_cast<char *>(helper_),
                      const_cast<char *>(settings_),
                      const_cast<char *>(operation.c_str()),
                      value.data(),
                      nullptr};
      pid_t child;
      ready = posix_spawnattr_setflags(&attr, flags) == 0 && posix_spawnattr_setpgroup(&attr, 0) == 0 &&
              posix_spawn(&child, python_, &actions, &attr, args, environ) == 0;
      if (ready)
        worker.pid = child;
      posix_spawnattr_destroy(&attr);
    }
    posix_spawn_file_actions_destroy(&actions);
  }
  close(out[1]);
  if (worker.pid < 0) {
    close(out[0]);
    return false;
  }
  worker.fd = out[0];
  return true;
}

void Agent::Child::close() {
  if (fd >= 0)
    ::close(fd);
  fd = -1;
  if (pid > 0) {
    kill(-pid, SIGKILL);
    while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {
    }
    pid = -1;
  }
  buffer.clear();
}

void Agent::on_shutdown() {
  watch_ = false;
  watcher_.close();
  job_.close();
}

// Keep the event stream independent of slow inventory jobs and interactive controls.
// Each record is a delta. A JSON null explicitly invalidates a previously available reading.
bool Agent::read_watch_() {
  if (watcher_.pid < 0) {
    watch_seen_ = millis();
    return start_(watcher_, "watch", -1);
  }
  char chunk[4096];
  ssize_t count = read(watcher_.fd, chunk, sizeof(chunk));
  if (count < 0)
    return (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) && millis() - watch_seen_ < 90000;
  if (count == 0)
    return false;
  auto &buffer = watcher_.buffer;
  buffer.append(chunk, count);
  if (buffer.size() > 16384)
    return false;
  size_t offset = 0;
  size_t end;
  while ((end = buffer.find('\n', offset)) != std::string::npos) {
    JsonDocument doc;
    if (deserializeJson(doc, buffer.data() + offset, end - offset) ||
        std::strcmp(doc["operation"] | "", "watch") != 0 || !doc["values"].is<JsonObject>())
      return false;
    auto values = doc["values"].as<JsonObject>();
    if (!watch_ok_ && values.size() == 0)
      return false;
    watch_seen_ = millis();
    if (values.size() != 0)
      publish_("watch", values, true);
    if (!watch_ok_) {
      watch_ok_ = true;
      ESP_LOGI(TAG, "macOS event listener ready");
      if (doc["polling"].is<const char *>())
        ESP_LOGI(TAG, "Using timed samples for unsupported notifications: %s", doc["polling"].as<const char *>());
      update_health_(false);
    }
    offset = end + 1;
  }
  buffer.erase(0, offset);
  return true;
}

void Agent::loop() {
  if (watch_ && !read_watch_()) {
    ESP_LOGW(TAG, "macOS event listener unavailable, retrying in 5s");
    watcher_.close();
    watch_ok_ = false;
    publish_("watch", JsonObject{});
    update_health_(true);
    watch_ = false;
    set_timeout(3, 5000, [this]() { watch_ = true; });
  }
  if (job_.pid < 0) {
    if (!pending_.operation.empty()) {
      if (millis() - pending_.time > 15000) {
        pending_ = {};
        action_status_(false, "Expired, try again");
        return;
      }
      current_ = std::move(pending_);
      pending_ = {};
    } else if (inventory_due_) {
      inventory_due_ = false;
      current_ = {"inventory"};
      // Startup already requests inventory. set_interval() would fire again
      // within seconds and could overwrite a manual refresh.
      set_timeout(1, inventory_ms_, [this]() { inventory_due_ = true; });
    } else if (live_due_) {
      live_due_ = false;
      current_ = {"live"};
    } else {
      return;
    }
    current_.time = millis();
    if (!start_(job_, current_.operation, current_.value))
      finish_(false);
    return;
  }
  if (millis() - current_.time > 60000) {
    finish_(false);
    return;
  }
  char chunk[4096];
  for (int i = 0; i < 4; i++) {
    ssize_t count = read(job_.fd, chunk, sizeof(chunk));
    if (count < 0) {
      if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
        finish_(false);
      return;
    }
    if (count == 0) {
      int status;
      pid_t result = waitpid(job_.pid, &status, WNOHANG);
      if (result == 0 || (result < 0 && errno == EINTR))
        return;
      job_.pid = -1;
      finish_(result > 0 && WIFEXITED(status) && WEXITSTATUS(status) == 0);
      return;
    }
    job_.buffer.append(chunk, count);
    if (job_.buffer.size() > 65536) {
      finish_(false);
      return;
    }
  }
}

void Agent::action_status_(bool success, const char *message) {
  JsonDocument doc;
  doc["last_action"] = message;
  doc["action_success"] = success;
  publish_("status", doc.as<JsonObject>());
}

void Agent::finish_(bool success) {
  JsonDocument doc;
  const auto &op = current_.operation;
  bool valid = success && !deserializeJson(doc, job_.buffer) && doc["operation"].is<const char *>() &&
               op == doc["operation"].as<const char *>() && doc["values"].is<JsonObject>() && doc["ok"].is<bool>();
  job_.close();
  bool ok = valid && doc["ok"].as<bool>();
  if (!valid)
    ESP_LOGW(TAG, "Helper failed during %s", op.c_str());
  if (op == "inventory" || op == "refresh" || op == "live") {
    const bool live = op == "live";
    (live ? live_ok_ : inventory_ok_) = ok;
    publish_(live ? "live" : "inventory", valid ? doc["values"].as<JsonObject>() : JsonObject{});
    update_health_(!ok);
  }
  if (op != "inventory" && op != "live") {
    action_status_(ok, valid ? (doc["message"] | "No result") : "Agent helper failed");
    live_due_ = live_;
  }
}

void Agent::update_health_(bool failed) {
  bool healthy = inventory_ok_ && (!live_ || live_ok_) && (!watch_enabled_ || watch_ok_);
  if (healthy)
    status_clear_warning();
  else if (failed)
    status_set_warning();
  JsonDocument state;
  state["agent_healthy"] = healthy;
  publish_("status", state.as<JsonObject>());
}

void Agent::publish_(const std::string &group, JsonObject values, bool partial) {
  for (const auto &s : sensors_) {
    if (s.group == group && (!partial || values[s.key].is<JsonVariant>()))
      s.entity->publish_state(values[s.key].is<float>() ? values[s.key].as<float>() : NAN);
  }
  for (const auto &s : flags_) {
    if (s.group != group || (partial && !values[s.key].is<JsonVariant>()) ||
        (group == "status" && !values[s.key].is<bool>()))
      continue;
    if (values[s.key].is<bool>())
      s.entity->publish_state(values[s.key].as<bool>());
    else
      s.entity->invalidate_state();
  }
  for (const auto &s : texts_) {
    if (s.group == group && (!partial || values[s.key].is<JsonVariant>()) &&
        (group != "status" || values[s.key].is<const char *>()))
      s.entity->publish_state(values[s.key] | "unknown");
  }
  if (volume_ != nullptr && group == "watch" && (!partial || values["volume_level"].is<JsonVariant>()))
    volume_->publish_state(values["volume_level"].is<float>() ? values["volume_level"].as<float>() : NAN);
}
}  // namespace esphome::macos_agent
#endif
