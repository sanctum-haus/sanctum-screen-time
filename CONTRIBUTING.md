# Help with sanctum-screen-time

Thank you. The [guide of the organisation](https://github.com/sanctum-haus/.github/blob/main/CONTRIBUTING.md) has the general part. This page has what is special here.

## Set up and test

```sh
make install-dev
make check
```

The tests need no router and no network. Please add 1 for each change.

## Nothing private, ever

This program is about families. So a check stops each pull request that holds:

- a real device address. Use `02:00:00:XX:XX:XX` or `FA:CE:DE:CA:CA:XX`
- a real network address. Use `192.0.2.X`
- a real name, a home folder, a database file, or a key

Run it yourself with `make prepush`.

## Good first changes

- A guide for the key pair of a Firewalla
- A bridge to another kind of router
- A schedule for a country that has other school holidays

## License of your change

Your change is published under the [license of this project](LICENSE). You keep your copyright.
