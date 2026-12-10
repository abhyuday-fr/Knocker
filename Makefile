CXX = g++
CFLAGS = -Wall -Wextra -Werror -g -O2

all: knocker knocker-epoll knocker-epoll-timer knocker-epoll-timer-2k knocker-intrusive knocker-intrusive-2k knocker-intrusive-deadline knocker-threadpool

knocker:
	$(CXX) $(CFLAGS) knocker.cc -o $@

knocker-epoll:
	$(CXX) $(CFLAGS) knocker-epoll.cc -o $@

knocker-epoll-timer:
	$(CXX) $(CFLAGS) knocker-epoll-timer.cc -o $@

knocker-intrusive:
	$(CXX) $(CFLAGS) knocker-intrusive.cc -o $@

knocker-epoll-timer-2k:
	$(CXX) $(CFLAGS) -DMAX_IN_FLIGHT=2000 knocker-epoll-timer.cc -o $@

knocker-intrusive-2k:
	$(CXX) $(CFLAGS) -DMAX_IN_FLIGHT=2000 knocker-intrusive.cc -o $@

knocker-intrusive-deadline:
	$(CXX) $(CFLAGS) knocker-intrusive-deadline.cc -o $@

knocker-threadpool:
	$(CXX) $(CFLAGS) knocker-threadpool.cc -o $@

clean:
	rm -rf knocker knocker-epoll knocker-epoll-timer knocker-intrusive knocker-threadpool knocker-epoll-timer-2k knocker-intrusive-2k knocker-intrusive-deadline

.PHONY: all clean
