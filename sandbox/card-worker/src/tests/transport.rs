//! Use the worker's HTTP and TLS settings over connected streams without binding ports.
use super::{common::Settings, test_clients};
use crate::{Status, load_config, make_card};
use std::{
    io::{Read, Write},
    os::unix::net::UnixStream,
    sync::mpsc::Sender,
    time::Duration,
};
use ureq::{
    Agent, Error,
    unversioned::{
        resolver::{ResolvedSocketAddrs, Resolver},
        transport::{
            Buffers, ConnectionDetails, Connector, LazyBuffers, NextTimeout, RustlsConnector,
            Transport,
        },
    },
};

// The connector uses the URI port. Keep the gateway name out of DNS.
#[derive(Debug)]
struct Offline;

impl Resolver for Offline {
    fn resolve(
        &self,
        uri: &ureq::http::Uri,
        _: &ureq::config::Config,
        _: NextTimeout,
    ) -> Result<ResolvedSocketAddrs, Error> {
        let mut addresses = self.empty();
        addresses.push(([127, 0, 0, 1], uri.port_u16().unwrap()).into());
        Ok(addresses)
    }
}

#[derive(Clone, Debug)]
struct Routes(Vec<(u16, Sender<UnixStream>)>);

impl Connector for Routes {
    type Out = Stream;

    fn connect(&self, details: &ConnectionDetails, _: Option<()>) -> Result<Option<Stream>, Error> {
        assert!(details.config.proxy().is_none());
        let port = details.uri.port_u16().unwrap();
        let (_, server) = self
            .0
            .iter()
            .find(|(p, _)| *p == port)
            .expect("unexpected destination");
        let (client, peer) = UnixStream::pair()?;
        for socket in [&client, &peer] {
            socket.set_read_timeout(Some(Duration::from_secs(3)))?;
            socket.set_write_timeout(Some(Duration::from_secs(3)))?;
        }
        server.send(peer).unwrap();
        Ok(Some(Stream(client, LazyBuffers::new(8192, 8192))))
    }
}

#[derive(Debug)]
struct Stream(UnixStream, LazyBuffers);

impl Transport for Stream {
    fn buffers(&mut self) -> &mut dyn Buffers {
        &mut self.1
    }

    fn transmit_output(&mut self, amount: usize, _: NextTimeout) -> Result<(), Error> {
        Ok(self.0.write_all(&self.1.output()[..amount])?)
    }

    fn await_input(&mut self, _: NextTimeout) -> Result<bool, Error> {
        let n = self.0.read(self.1.input_append_buf())?;
        self.1.input_appended(n);
        Ok(n > 0)
    }

    fn is_open(&mut self) -> bool {
        false // Each test response closes its connection.
    }
}

pub fn run(
    settings: &Settings,
    job: &str,
    recipe: &str,
    routes: Vec<(u16, Sender<UnixStream>)>,
) -> Status {
    let cfg = load_config(&settings.path, settings.uid).unwrap();
    let mut clients = test_clients(&cfg).unwrap();
    let routes = Routes(routes);
    for client in [&mut clients.intake, &mut clients.picture] {
        let connector = routes.clone().chain(RustlsConnector::default());
        *client = Agent::with_parts(client.config().clone(), connector, Offline);
    }
    make_card(&clients, &cfg, job, recipe)
}
