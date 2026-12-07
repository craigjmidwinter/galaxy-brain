"""eye — the interface layer's workspace composer.

eye arranges what you sit in front of: a tmux layout of SLOTS, one of which is a
navigator (`fab`, skein's generic client), one of which is pinned to a session you always want
visible, one of which hops through a cycle of others, and any number of which run whatever
command you like.

It is deliberately NOT a viewer and not a fabric client. It composes an arrangement and drives
tmux to realise it; everything it knows about which sessions exist, it asks skein.
"""
