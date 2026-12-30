<h1>{{ $user->name }}</h1>

@if ($user->orders->isEmpty())
    <p>No orders yet.</p>
@endif

<ul>
    @foreach ($user->orders as $order)
        <li>{{ $order->total }}</li>
    @endforeach
</ul>
