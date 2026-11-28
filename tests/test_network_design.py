from garmin_node.network import BootGPIO, NetworkController, NetworkMode, WifiProfile


def test_boot_low_selects_saved_wifi_and_never_reads_gpio_again():
    gpio = BootGPIO([False, False, False])
    controller = NetworkController(
        profiles=[WifiProfile(name="garmin-wifi-home", ssid="home", password="x" * 8, priority=10)],
        gpio=gpio,
    )

    status = controller.boot(available_ssids={"home"})
    gpio.set_level(True)

    assert status.mode is NetworkMode.SAVED_WIFI
    assert status.selected_profile == "garmin-wifi-home"
    assert status.access_pin_required is True
    assert status.ssh_allowed is True
    assert status.ssh_keys_only is True
    assert controller.status().mode is NetworkMode.SAVED_WIFI
    assert gpio.read_count == 3


def test_profile_store_persists_validated_profiles_without_returning_password(tmp_path):
    from garmin_node.database import Database
    from garmin_node.network_settings import NetworkSettingsStore

    database = Database(tmp_path / "network.db")
    database.migrate()
    store = NetworkSettingsStore(database)

    result = store.replace([WifiProfile("garmin-wifi-home", "home", "x" * 8, 20)])

    assert result == {"profiles": [{"name": "garmin-wifi-home", "ssid": "home", "priority": 20}], "queued_on_reboot": True, "mock_only": True}
    assert store.profiles() == (WifiProfile("garmin-wifi-home", "home", "x" * 8, 20),)


def test_gpio_high_unstable_and_failed_wifi_all_choose_deterministic_ap():
    high = NetworkController(gpio=BootGPIO([True, True, True])).boot()
    unstable = NetworkController(gpio=BootGPIO([False, True, False])).boot()
    failed = NetworkController([WifiProfile("garmin-wifi-home", "home", "x" * 8, 1)], BootGPIO([False] * 3)).boot({"home"}, connect=lambda _: False)

    assert (high.mode, high.reason, high.leds.red.value) == (NetworkMode.ACCESS_POINT, "jumper-not-requested", "pulse")
    assert (unstable.mode, unstable.reason, unstable.leds.red.value) == (NetworkMode.ACCESS_POINT, "unstable-gpio", "pulse")
    assert (failed.mode, failed.reason, failed.leds.red.value) == (NetworkMode.ACCESS_POINT, "saved-wifi-unavailable", "pulse")
    for status in (high, unstable, failed):
        assert status.access_pin_required is True
        assert status.ssh_allowed is False
        assert status.ssh_keys_only is False
        assert status.ap_ssid == "GARMIN-NODE"
        assert status.ap_address == "192.168.50.1/24"


def test_gpio_read_error_fails_closed_to_blinking_access_point():
    class BrokenGPIO:
        def sample(self):
            raise OSError("simulated read error")

    status = NetworkController(gpio=BrokenGPIO()).boot()

    assert (status.mode, status.reason, status.leds.red.value, status.ssh_allowed) == (NetworkMode.ACCESS_POINT, "gpio-read-error", "pulse", False)


def test_profiles_are_priority_ordered_and_changes_are_queued_until_reboot():
    first = WifiProfile("garmin-wifi-first", "first", "x" * 8, 20)
    second = WifiProfile("garmin-wifi-second", "second", "y" * 8, 10)
    controller = NetworkController([second, first], BootGPIO([False] * 3))

    before = controller.boot({"first", "second"})
    controller.queue_profiles([second])

    assert before.selected_profile == "garmin-wifi-first"
    assert before.ssh_allowed is True
    assert before.ssh_keys_only is True
    assert before.leds.red.value == "steady"
    assert before.leds.yellow_owner.value == "garmin-importer"
    assert before.leds.red_owner.value == "network-controller"
    assert controller.status() == before


def test_failed_higher_priority_candidate_tries_next_available_profile():
    first = WifiProfile("garmin-wifi-first", "first", "x" * 8, 20)
    second = WifiProfile("garmin-wifi-second", "second", "y" * 8, 10)
    status = NetworkController([second, first], BootGPIO([False] * 3)).boot({"first", "second"}, connect=lambda profile: profile.name == second.name)

    assert status.mode is NetworkMode.SAVED_WIFI
    assert status.attempted_profiles == (first.name, second.name)
    assert status.selected_profile == second.name


def test_profile_validation_limits_names_count_and_credentials():
    from garmin_node.network import ProfileValidationError, validate_profiles

    bad_name = WifiProfile("home", "ssid", "x" * 8, 1)
    too_many = [WifiProfile(f"garmin-wifi-{item}", f"ssid-{item}", "x" * 8, item) for item in range(4)]
    for profiles in ([bad_name], too_many, [WifiProfile("garmin-wifi-ok", "ssid", "short", 1)]):
        try:
            validate_profiles(profiles)
        except ProfileValidationError:
            pass
        else:
            raise AssertionError("invalid profile accepted")
